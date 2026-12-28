#!/usr/bin/env python3
"""Idempotently prepare the Airsonic-Advanced experiment's initial state.

The application runs its Liquibase migration inside the Spring Boot process,
so this initializer starts after the native launcher and waits for the
application to answer. It then uses only the product's own HTTP interfaces:

* Subsonic REST /rest/changePassword to add the public administrator password;
* the credentials settings form (native PUT) to delete the migration-seeded
  legacy noop credential;
* Subsonic REST /rest/startScan and /rest/search3 to index the offline test
  library, which the entrypoint copied into the media volumes before the
  application started.

No SQL is executed against the business schema. If the completion marker
exists, the initializer exits without touching runtime state, so a library
that was changed at runtime is never seeded over again.

Marker: $AIRSONIC_DIR/airsonic/.wcs-initialized
"""

import base64
import http.cookiejar
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# The Subsonic REST protocol version declared by the bundled XSD. Basic
# authentication already establishes the principal, but supplying v/c keeps
# request-parameter authentication as a fallback.
REST_VERSION = "1.15.0"
REST_CLIENT = "wcs-initialize"

# The migration in schema25.xml creates the administrator with password
# "admin"; user credentials were later migrated to encoder "legacynoop".
MIGRATION_ADMIN_PASSWORD = "admin"
LEGACY_ENCODER = "legacynoop"

MARKER_NAME = ".wcs-initialized"


def log(message):
    print("[airsonic-init] {}".format(message), flush=True)


class HttpClient:
    """Small cookie-aware HTTP client with optional HTTP Basic authentication."""

    def __init__(self, base_url, username=None, password=None):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies)
        )

    def request(self, path, params=None, data=None, timeout=30):
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
        if self.username is not None:
            token = base64.b64encode(
                "{}:{}".format(self.username, self.password).encode("utf-8")
            ).decode("ascii")
            headers["Authorization"] = "Basic " + token
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data, doseq=True).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(url, data=body, headers=headers)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return (
                    response.getcode(),
                    response.read().decode("utf-8", "replace"),
                    response.headers,
                )
        except urllib.error.HTTPError as error:
            return (
                error.code,
                error.read().decode("utf-8", "replace"),
                error.headers,
            )


def rest(client, operation, params=None, timeout=30):
    query = dict(params or {})
    query.setdefault("v", REST_VERSION)
    query.setdefault("c", REST_CLIENT)
    status, body, _ = client.request(
        "/rest/" + operation, params=query, timeout=timeout
    )
    return status, body


def parse_subsonic_response(body):
    """Parse either the XML or the JSON representation of a REST response."""
    text = body.strip()
    if not text:
        return {}
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r'status="(ok|failed)"', text)
        return {"status": match.group(1)} if match else {}
    if not isinstance(document, dict):
        return {}
    root = (
        document.get("subsonic-response")
        or document.get("subsonicResponse")
        or document
    )
    return root if isinstance(root, dict) else {}


def ping_ok(client):
    status, body = rest(client, "ping")
    return status == 200 and parse_subsonic_response(body).get("status") == "ok"


def wait_for_application(base_url, timeout):
    probe = HttpClient(base_url)
    deadline = time.time() + timeout
    last_status = None
    while time.time() < deadline:
        # The entrypoint starts this initializer before it execs the launcher,
        # so the first probes race the embedded server's listening socket.
        # Connection failures are expected and must not abort the wait.
        try:
            status, body, _ = probe.request("/rest/ping", timeout=10)
        except (urllib.error.URLError, OSError) as error:
            last_status = repr(error)
            time.sleep(2)
            continue
        last_status = status
        if status == 200 and "subsonic-response" in body:
            log("application is answering REST requests")
            return
        time.sleep(2)
    raise RuntimeError(
        "application did not answer /rest/ping within {}s (last HTTP status: {})".format(
            timeout, last_status
        )
    )


def change_password(client, username, password):
    status, body = rest(
        client,
        "changePassword",
        {"username": username, "password": password},
    )
    if status != 200:
        raise RuntimeError(
            "REST changePassword failed with HTTP {}: {}".format(status, body[:300])
        )


def parse_credential_rows(html):
    """Extract the rendered credential form rows from credentialsSettings.view."""
    rows = []
    for block in re.findall(r"<tr\b.*?</tr>", html, re.S):
        match = re.search(
            r'name="credentials\[(\d+)\]\.hash"[^>]*\bvalue="([^"]*)"',
            block,
            re.S,
        )
        if not match:
            continue
        index = int(match.group(1))
        hash_value = match.group(2)
        select = re.search(
            r'name="credentials\[{}\]\.encoder".*?</select>'.format(index),
            block,
            re.S,
        )
        if not select:
            raise RuntimeError(
                "credential row {} has no encoder select".format(index)
            )
        encoder = None
        for attributes in re.findall(r"<option\b([^>]*)>", select.group(0), re.S):
            if re.search(r"\bselected\b", attributes):
                value = re.search(r'\bvalue="([^"]*)"', attributes)
                if value:
                    encoder = value.group(1)
        if encoder is None:
            raise RuntimeError(
                "credential row {} has no selected encoder".format(index)
            )
        expiration = re.search(
            r'name="credentials\[{}\]\.expiration"[^>]*\bvalue="([^"]*)"'.format(
                index
            ),
            block,
            re.S,
        )
        rows.append(
            {
                "index": index,
                "hash": hash_value,
                "encoder": encoder,
                "expiration": expiration.group(1) if expiration else "",
                "airsonic": ">Airsonic<" in block,
            }
        )
    return rows


def delete_legacy_credential(client):
    """Delete the migration-seeded legacynoop AIRSONIC credential via the form."""
    status, html, _ = client.request("/credentialsSettings.view")
    if status != 200 or "credentials[" not in html:
        raise RuntimeError(
            "could not read /credentialsSettings.view (HTTP {}); the public "
            "administrator credential is not usable".format(status)
        )
    csrf = re.search(r'name="_csrf" value="([^"]+)"', html)
    if not csrf:
        raise RuntimeError("credentialsSettings page has no CSRF token")
    rows = parse_credential_rows(html)
    if not rows:
        raise RuntimeError("credentialsSettings page rendered no credentials")
    legacy_indexes = {
        row["index"]
        for row in rows
        if row["airsonic"] and row["encoder"] == LEGACY_ENCODER
    }
    if not legacy_indexes:
        log("no migration-seeded legacy noop credential remains")
        return

    # Submit every rendered row exactly as the browser would; leaving a row out
    # would create a sparse bound list. Only the legacy rows are marked for
    # deletion. Unchanged rows keep their encoder, expiration and hash.
    form = {"_method": "put", "_csrf": csrf.group(1)}
    for row in rows:
        index = row["index"]
        form["credentials[{}].encoder".format(index)] = row["encoder"]
        form["credentials[{}].hash".format(index)] = row["hash"]
        form["credentials[{}].expiration".format(index)] = row["expiration"]
        form["_credentials[{}].markedForDeletion".format(index)] = "on"
        if index in legacy_indexes:
            form["credentials[{}].markedForDeletion".format(index)] = "true"

    status, body, _ = client.request("/credentialsSettings.view", data=form)
    if status not in (200, 302, 303):
        raise RuntimeError(
            "credential deletion failed with HTTP {}: {}".format(status, body[:300])
        )

    status, html, _ = client.request("/credentialsSettings.view")
    if status != 200:
        raise RuntimeError(
            "could not re-read credentialsSettings after deletion (HTTP {})".format(
                status
            )
        )
    remaining = [
        row
        for row in parse_credential_rows(html)
        if row["airsonic"] and row["encoder"] == LEGACY_ENCODER
    ]
    if remaining:
        raise RuntimeError(
            "legacy noop credential is still present after the native PUT"
        )
    log("deleted {} migration-seeded legacy noop credential(s)".format(len(legacy_indexes)))


SEED_LIBRARY = Path("/opt/wcs/seed-library")
SEEDED_DIRECTORIES = ("music", "music-extra", "playlists")


def read_library_manifest():
    if not (SEED_LIBRARY / "manifest.json").is_file():
        raise RuntimeError(
            "missing offline test library {}".format(SEED_LIBRARY)
        )
    return json.loads(
        (SEED_LIBRARY / "manifest.json").read_text(encoding="utf-8")
    )


def verify_library(airsonic_home, manifest):
    """Check that the entrypoint seeded every file of the offline test library."""
    installed = 0
    for name in SEEDED_DIRECTORIES:
        installed += sum(
            1
            for path in (Path(airsonic_home) / name).rglob("*")
            if path.is_file() and not path.is_symlink() and path.name != ".gitkeep"
        )
    expected = manifest["files"]
    if installed < expected:
        raise RuntimeError(
            "offline test library is incomplete: {} of {} files in {}".format(
                installed, expected, airsonic_home
            )
        )
    log("offline test library present under {} ({} files)".format(airsonic_home, installed))


def search_songs(client, query, minimum):
    status, body = rest(
        client,
        "search3",
        {
            "query": query,
            "artistCount": "0",
            "albumCount": "0",
            "songCount": str(max(20, minimum * 2)),
            "f": "json",
        },
    )
    if status != 200:
        return [], body
    root = parse_subsonic_response(body)
    result = root.get("searchResult3") or root.get("searchResult") or {}
    if not isinstance(result, dict):
        return [], body
    songs = result.get("song") or []
    if isinstance(songs, dict):
        songs = [songs]
    return songs, body


def scan_status(client):
    status, body = rest(client, "getScanStatus", {"f": "json"})
    if status != 200:
        return None, body
    result = parse_subsonic_response(body).get("scanStatus") or {}
    return result if isinstance(result, dict) else {}, body


def scan_and_wait(client, probe, timeout):
    """Start a scan and wait until the index exposes the library's probe songs."""
    status, body = rest(client, "startScan", timeout=60)
    if status != 200:
        raise RuntimeError(
            "REST startScan failed with HTTP {}: {}".format(status, body[:300])
        )
    query, minimum = probe["query"], int(probe["minimum_songs"])
    deadline = time.time() + timeout
    while time.time() < deadline:
        state, _ = scan_status(client)
        songs, body = search_songs(client, query, minimum)
        # The count is read while a scan is still writing; only trust it once
        # the scan has finished and every probe song is indexed.
        if state is not None and not state.get("scanning") and len(songs) >= minimum:
            log(
                "media index exposes {} song(s) matching {!r} (scan count {})".format(
                    len(songs), query, state.get("count")
                )
            )
            return
        time.sleep(2)
    raise RuntimeError(
        "fewer than {} songs matching {!r} were indexed within {}s (last: {})".format(
            minimum, query, timeout, body[:200]
        )
    )


def read_initial_values():
    path = Path("/opt/wcs/input/provided_resource_values.json")
    document = json.loads(path.read_text(encoding="utf-8"))
    account = document["resources"]["InitialAdministratorAccount"]
    return (
        account["INITIAL_ADMIN_USERNAME"],
        account["INITIAL_ADMIN_PASSWORD"],
    )


def main():
    airsonic_home = Path(os.environ.get("AIRSONIC_DIR", "/var"))
    marker = airsonic_home / "airsonic" / MARKER_NAME
    if marker.exists():
        log("completion marker {} exists; leaving runtime state untouched".format(marker))
        return 0

    base_url = "http://127.0.0.1:{}".format(os.environ.get("AIRSONIC_PORT", "80"))
    ready_timeout = int(os.environ.get("WCS_INIT_READY_TIMEOUT", "300"))
    scan_timeout = int(os.environ.get("WCS_INIT_SCAN_TIMEOUT", "300"))

    username, password = read_initial_values()
    wait_for_application(base_url, ready_timeout)

    public_client = HttpClient(base_url, username, password)
    default_client = HttpClient(base_url, username, MIGRATION_ADMIN_PASSWORD)
    if ping_ok(public_client):
        log("configured administrator password already authenticates")
    elif ping_ok(default_client):
        log("rotating the migration-seeded administrator credential")
        change_password(default_client, username, password)
        if not ping_ok(public_client):
            raise RuntimeError(
                "the new administrator credential does not authenticate after "
                "/rest/changePassword"
            )
    else:
        raise RuntimeError(
            "neither the configured password nor the migration default "
            "authenticates as {!r}; refusing to overwrite runtime state".format(
                username
            )
        )

    delete_legacy_credential(public_client)
    airsonic_home = Path(os.environ.get("AIRSONIC_DIR", "/var"))
    manifest = read_library_manifest()
    verify_library(airsonic_home, manifest)
    scan_and_wait(public_client, manifest["probe"], scan_timeout)

    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "website": "airsonic-advanced",
                "administrator": username,
                "library_files": manifest["files"],
                "initialized_at": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
                ),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    log("initialization complete; marker written to {}".format(marker))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
