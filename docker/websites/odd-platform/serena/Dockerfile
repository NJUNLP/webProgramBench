# syntax=docker/dockerfile:1

# ODD Platform source-analysis image. It is independent of the Java 17 / Spring Boot runtime
# image: Serena 1.7.0 runs on Python 3.12, Java symbols are served by Eclipse JDT LS in the
# default vscode-java VSIX mode (bundled JRE 21 plus Gradle), and TypeScript symbols by
# typescript-language-server on Node 24.
#
# The build performs two real symbol probes per language, each querying a symbol that exists in
# this snapshot:
#   1. with network access, so the VSIX, Gradle distribution, TypeScript packages and the
#      language-server caches are downloaded and the project is indexed;
#   2. with --network=none, restarting the servers from the image layers to prove the warm cache
#      is self-contained.
# The receipts are kept at /opt/wcs/serena-probe-java.json and /opt/wcs/serena-probe-ts.json;
# /opt/wcs/serena-probe.json remains the last probe as documented in docs/wcs-docker/serena.md.

FROM node:24-bookworm-slim AS node

FROM ubuntu:24.04

# JDK 21 runs JDT LS's Gradle import and the project's Gradle wrapper; JDT LS itself uses the
# JRE bundled in vscode-java. unzip is needed to unpack the VSIX; libncurses6 and libsctp1 are
# required by the bundled JVM.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git python3.12 python3.12-venv \
        openjdk-21-jdk-headless unzip libncurses6 libsctp1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0'

# JDT LS's Gradle importer stores the project cache in <project>/.gradle, which cannot be
# created on the read-only /source mount used both here and at runtime. Serena 1.7.0
# hard-codes java.import.gradle.enabled=true in its initialization options and does not
# expose that setting (nor a project-cache-dir override), so disable the Gradle importer and
# let JDT LS index the Java sources through its invisible-project importer. Symbol
# navigation and body retrieval only need the source AST; dependency classpath resolution is
# not required for the warm probe or the adaptation workflow.
RUN python3.12 - <<'PY'
from pathlib import Path

path = Path(
    "/opt/serena/lib/python3.12/site-packages/solidlsp/language_servers/eclipse_jdtls.py"
)
text = path.read_text()
old = '                            "gradle": {\n                                "enabled": True,'
new = '                            "gradle": {\n                                "enabled": False,'
if old not in text:
    raise SystemExit("unexpected Serena EclipseJDTLS layout: Gradle importer block not found")
path.write_text(text.replace(old, new, 1))
if new not in path.read_text():
    raise SystemExit("Serena Gradle importer patch did not apply")
PY

# Serena validates an explicitly configured gradle_user_home before the first Gradle import, so
# the directory must exist even though the wrapper populates it during the warm probe.
RUN mkdir -p /root/.gradle

ENV PATH="/opt/serena/bin:${PATH}" \
    JAVA_HOME="/usr/lib/jvm/java-21-openjdk-amd64"

# Configuration and the project index live outside /source. The global config carries the Java
# language-server settings so they apply regardless of project trust settings.
COPY serena/serena_config.yml /root/.serena/serena_config.yml

WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Java: warm vscode-java (JDT LS + JRE 21), Gradle and the JDT workspace, then prove the same
# symbol resolves without network.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        odd-platform-api/src/main/java/org/opendatadiscovery/oddplatform/service/AlertServiceImpl.java \
        AlertServiceImpl \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-java-warm.json
RUN --network=none --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        odd-platform-api/src/main/java/org/opendatadiscovery/oddplatform/service/AlertServiceImpl.java \
        AlertServiceImpl \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-java.json

# TypeScript: warm typescript-language-server (TypeScript 5.9.3 / typescript-language-server
# 5.1.3 defaults) and the project index, then repeat offline.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        odd-platform-ui/src/lib/hooks/useAppDateTime.ts useAppDateTime \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-ts-warm.json
RUN --network=none --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        odd-platform-ui/src/lib/hooks/useAppDateTime.ts useAppDateTime \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-ts.json

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
