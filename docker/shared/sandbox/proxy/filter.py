"""V2 URL-prefix policy through the delivered native plugin protocol."""
import re
import base64
import json
from pathlib import Path
from urllib.parse import SplitResult, unquote, urlsplit, urlunsplit
from urllib.request import proxy_bypass_environment

_UNRESERVED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
_PERCENT_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_GITHUB_REPOSITORY_HOSTS = frozenset(
    {
        "codeload.github.com",
        "raw.github.com",
        "raw.githubusercontent.com",
    }
)


class URLPrefix:
    """One configured prefix, without module-loader-sensitive decorators."""

    __slots__ = ("source", "key")

    def __init__(self, source: str, key: str) -> None:
        self.source = source
        self.key = key


def _decode_unreserved(value: str) -> str:
    """Decode only RFC 3986 unreserved escapes before comparison."""

    def replace(match: re.Match[str]) -> str:
        character = chr(int(match.group(1), 16))
        return character if character in _UNRESERVED else match.group(0).upper()

    return _PERCENT_ESCAPE.sub(replace, value)


def _has_owner_repository(path: str) -> bool:
    """Return whether an absolute path starts with non-empty owner/repo parts."""

    parts = path.split("/")
    return len(parts) >= 3 and bool(parts[1] and parts[2])


def _canonical_source_endpoint(host: str, path: str) -> tuple[str, str]:
    """Map project-addressable GitHub source endpoints to github.com/owner/repo.

    Only endpoints whose path exposes both owner and repository are mapped.
    Other githubusercontent.com resources (avatars, user images, opaque release
    objects, and so on) remain distinct and are not blocked by a repository
    rule.
    """

    if host in _GITHUB_REPOSITORY_HOSTS and _has_owner_repository(path):
        return "github.com", path

    folded_path = path.casefold()
    if host == "media.githubusercontent.com" and folded_path.startswith("/media/"):
        repository_path = path[len("/media") :]
        if _has_owner_repository(repository_path):
            return "github.com", repository_path

    if host == "api.github.com" and folded_path.startswith("/repos/"):
        repository_path = path[len("/repos") :]
        if _has_owner_repository(repository_path):
            return "github.com", repository_path

    return host, path


def _comparison_key(raw_url: str, *, configured: bool = False) -> str:
    """Return a case-insensitive, scheme- and single-www-insensitive URL key.

    HTTP and HTTPS share a key so changing only the scheme cannot bypass a
    source URL rule. A single conventional ``www.`` label is removed from both
    rules and requests. Known GitHub source endpoints that expose owner/repo in
    their paths share the canonical github.com key; unrelated subdomains and
    opaque githubusercontent.com resources remain significant.
    """

    value = raw_url.strip()
    if not value or any(character.isspace() for character in value):
        raise ValueError("URL is empty or contains whitespace")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(str(exc)) from exc

    scheme = parsed.scheme.casefold()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL must be an absolute HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain credentials")
    if configured and parsed.fragment:
        raise ValueError("blacklist URL must not contain a fragment")

    try:
        host = parsed.hostname.encode("idna").decode("ascii").casefold().rstrip(".")
    except UnicodeError as exc:
        raise ValueError("URL hostname is not valid IDNA") from exc
    if host.startswith("www."):
        host = host[4:]
    if not host:
        raise ValueError("URL hostname is empty")

    path = _decode_unreserved(parsed.path or "/")
    host, path = _canonical_source_endpoint(host, path)

    default_port = 443 if scheme == "https" else 80
    if port == default_port:
        port = None
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority = f"{authority}:{port}"

    path = path.casefold()
    query = _decode_unreserved(parsed.query).casefold()
    normalized = SplitResult("https", authority, path, query, "")
    # Remove the synthetic scheme. Keeping the leading // makes host boundaries
    # explicit, so a github.com rule never matches github.com.example.org.
    return urlunsplit(normalized).removeprefix("https:")



class PrefixFilter:
    def __init__(self, context):
        self.prefixes = tuple(_comparison_key(line.strip(), configured=True)
            for line in Path(context['policy_path']).read_text().splitlines()
            if line.strip() and not line.lstrip().startswith('#'))

    def check_request(self, request, route_result):
        for url in (route_result['originalTarget'], route_result['effectiveTarget']):
            if self.prefixes and _comparison_key(url).startswith(self.prefixes):
                return {'decision': 'deny', 'statusCode': 403, 'reason': 'wcs-url-prefix'}
        return {'decision': 'allow'}

    def check_response(self, response, route_result):
        return {'decision': 'allow'}


class WorkspaceUpstream:
    """Select transport upstream while the native host keeps URL policy control."""

    def __init__(self, config):
        from mitmproxy.net import server_spec

        self.via = None
        self.authorization = None
        self.bypass = {'no': ','.join(config.get('bypass', []))}
        if config.get('url'):
            parsed = urlsplit(config['url'])
            if parsed.username is not None:
                credentials = unquote(parsed.username) + ':' + unquote(parsed.password or '')
                self.authorization = 'Basic ' + base64.b64encode(credentials.encode()).decode()
                parsed = parsed._replace(netloc=parsed.netloc.rpartition('@')[2])
            self.via = server_spec.parse(urlunsplit(parsed), 'http')

    def request(self, flow):
        from mitmproxy.connection import Server

        if self.via is None:
            return
        hosts = {flow.request.host, flow.request.pretty_host}
        if flow.server_conn.address:
            hosts.add(flow.server_conn.address[0])
        direct = any(proxy_bypass_environment(host, self.bypass) or
                     proxy_bypass_environment(f'{host}:{flow.request.port}', self.bypass)
                     for host in hosts)
        via = None if direct else self.via
        if flow.server_conn.via != via:
            connection = flow.server_conn
            if connection.connected:
                flow.server_conn = Server(address=connection.address, tls=connection.tls,
                    sni=connection.sni, transport_protocol=connection.transport_protocol)
            flow.server_conn.via = via

    def http_connect_upstream(self, flow):
        # Authentication belongs to the proxy CONNECT, never the origin request.
        if self.authorization:
            flow.request.headers['Proxy-Authorization'] = self.authorization


def create_tool(context):
    from mitmproxy import ctx

    config = json.loads(Path('/run/hivekit/proxy/wcs-upstream.json').read_text())
    ctx.master.addons.add(WorkspaceUpstream(config))
    return PrefixFilter(context)
