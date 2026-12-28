"""Give JDT LS Maven the proxy environment supplied by the workspace."""

import os
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET


def configure_maven():
    tree = ET.parse("/source/.mvn/settings.xml")
    root = tree.getroot()
    namespace = root.tag.partition("}")[0][1:]
    ET.register_namespace("", namespace)

    def tag(name):
        return f"{{{namespace}}}{name}"

    existing = root.find(tag("proxies"))
    if existing is not None:
        root.remove(existing)
    # WCS uses one mixed proxy for both HTTP and HTTPS. Maven's HTTP proxy
    # also handles HTTPS repositories through CONNECT.
    value = next(
        (os.environ[key] for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy") if os.environ.get(key)),
        "",
    )
    if value:
        url = urlsplit(value)
        bypass = set()
        for entry in os.environ.get("NO_PROXY", os.environ.get("no_proxy", "")).split(","):
            entry = entry.strip()
            if entry:
                bypass.add(entry if not entry.startswith(".") else "*" + entry)
                if entry.startswith("."):
                    bypass.add(entry[1:])
        fields = {
            "id": "workspace",
            "active": "true",
            "protocol": url.scheme,
            "host": url.hostname,
            "port": str(url.port or (443 if url.scheme == "https" else 80)),
            "nonProxyHosts": "|".join(sorted(bypass)),
        }
        if url.username is not None:
            fields["username"] = unquote(url.username)
        if url.password is not None:
            fields["password"] = unquote(url.password)
        proxy = ET.SubElement(ET.SubElement(root, tag("proxies")), tag("proxy"))
        for name, value in fields.items():
            ET.SubElement(proxy, tag(name)).text = value
    destination = Path.home() / ".m2/settings.xml"
    destination.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(tree, space="  ")
    tree.write(destination, encoding="utf-8", xml_declaration=True)
    destination.chmod(0o600)


if __name__ == "__main__":
    configure_maven()
    os.execvp(sys.argv[1], sys.argv[1:])
