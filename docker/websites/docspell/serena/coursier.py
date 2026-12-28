#!/usr/bin/env python3
"""Pass standard proxy settings to the native Coursier launcher."""

import os
import sys
from urllib.parse import unquote, urlsplit


def main():
    options = []
    for protocol in ("http", "https"):
        value = os.environ.get(f"{protocol}_proxy") or os.environ.get(f"{protocol.upper()}_PROXY")
        if not value:
            continue
        proxy = urlsplit(value)
        options.extend([
            f"-J-D{protocol}.proxyHost={proxy.hostname}",
            f"-J-D{protocol}.proxyPort={proxy.port or (443 if proxy.scheme == 'https' else 80)}",
        ])
        if proxy.username is not None:
            options.append(f"-J-D{protocol}.proxyUser={unquote(proxy.username)}")
        if proxy.password is not None:
            options.append(f"-J-D{protocol}.proxyPassword={unquote(proxy.password)}")
    excluded = os.environ.get("no_proxy") or os.environ.get("NO_PROXY")
    if excluded:
        hosts = []
        for host in excluded.split(","):
            host = host.strip()
            hosts.extend(["*" + host, host[1:]] if host.startswith(".") else [host])
        options.append("-J-Dhttp.nonProxyHosts=" + "|".join(hosts))
    binary = "/usr/local/libexec/coursier"
    os.execv(binary, [binary, *options, *sys.argv[1:]])


if __name__ == "__main__":
    main()
