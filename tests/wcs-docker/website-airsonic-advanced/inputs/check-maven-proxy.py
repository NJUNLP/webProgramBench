"""Check the native Maven settings produced when the Serena container starts."""

import json
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET


namespace = {"m": "http://maven.apache.org/SETTINGS/1.2.0"}
path = Path.home() / ".m2/settings.xml"
settings = ET.parse(path)
source = ET.parse("/source/.mvn/settings.xml")


def mirrors(tree):
    return [
        tuple((element.tag, element.text or "") for element in mirror)
        for mirror in tree.findall("m:mirrors/m:mirror", namespace)
    ]


assert mirrors(settings) == mirrors(source), "Upstream Maven mirrors changed"
assert path.stat().st_mode & 0o777 == 0o600
expected = next(
    (os.environ[key] for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy") if os.environ.get(key)),
    "",
)
proxies = settings.findall("m:proxies/m:proxy", namespace)
assert len(proxies) == int(bool(expected))
if expected:
    url = urlsplit(expected)
    proxy = proxies[0]
    assert proxy.findtext("m:host", namespaces=namespace) == url.hostname
    assert proxy.findtext("m:port", namespaces=namespace) == str(url.port or (443 if url.scheme == "https" else 80))
    assert proxy.findtext("m:username", namespaces=namespace) == (unquote(url.username) if url.username is not None else None)
    assert proxy.findtext("m:password", namespaces=namespace) == (unquote(url.password) if url.password is not None else None)
    bypass = set(proxy.findtext("m:nonProxyHosts", namespaces=namespace).split("|"))
    assert {"localhost", "127.0.0.1", "*.test"} <= bypass
print(json.dumps({"workspace_proxy_applied": bool(expected), "upstream_mirrors_preserved": True, "internal_hosts_bypassed": True}))
