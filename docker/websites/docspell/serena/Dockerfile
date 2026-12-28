# syntax=docker/dockerfile:1

# Docspell source-analysis image. It is independent of the application runtime
# image (Scala 2.13 application, JDK 21, Elm 0.19.1 web UI): Serena 1.7.0 runs on
# Python 3.12, Scala symbols are served by Metals 1.6.4 (bootstrapped by Coursier,
# backed by sbt 1.11.7) and Elm symbols by @elm-tooling/elm-language-server 2.8.0
# with the Elm 0.19.1-6 compiler. Metals is bootstrapped by Serena's own
# runtime-dependency setup; the Elm toolchain is installed system-wide at the
# pinned versions so ELM_HOME can be prewarmed for offline symbol queries.
#
# The build performs a real symbol probe for each language, each querying a
# symbol that exists in this snapshot:
#   1. with network access, so Metals, the Elm packages and the language-server
#      caches are downloaded/indexed;
#   2. with --network=none, restarting the servers from the image layers to prove
#      the warm cache is self-contained.
# The receipts are kept at /opt/wcs/serena-probe-scala.json and
# /opt/wcs/serena-probe-elm.json; /opt/wcs/serena-probe.json remains the last
# probe as documented in docs/wcs-docker/serena.md.
#
# /source is mounted read-only. The source branch therefore tracks two symlinks
# into the analysis volume, so the language servers can still persist their own
# state while the complete source tree stays immutable:
#   .metals                        -> /var/lib/wcs/serena/metals
#   modules/webapp/elm-stuff       -> /var/lib/wcs/serena/elm-stuff

FROM node:24-bookworm-slim AS node

FROM ubuntu:24.04

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64

RUN apt-get update && apt-get install -y --no-install-recommends \
        bash \
        build-essential \
        ca-certificates \
        curl \
        git \
        libncurses6 \
        libsctp1 \
        openjdk-21-jdk-headless \
        procps \
        python3.12 \
        python3.12-venv \
        unzip \
        xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Reuse the Node image instead of installing a second Node from apt. npm is
# needed for the Elm language server and the Elm compiler.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Install the exact Elm toolchain that Serena 1.7.0 would otherwise download
# on its first online run. A system-wide install keeps the pinned versions and
# makes the package-cache warm-up below possible; Serena detects both binaries
# on PATH and uses them directly (see Scala/Elm defaults in its solidlsp).
RUN npm install --global --no-audit --no-fund \
        '@elm-tooling/elm-language-server@2.8.0' \
        'elm@0.19.1-6'

# Metals uses the project's sbt build for build-import prompts. The import is
# declined (see serena_config.yml), but sbt is kept so Metals' build detection
# and any future operator-driven import work offline against this snapshot.
ARG SBT_VERSION=1.11.7
RUN curl -fsSL "https://github.com/sbt/sbt/releases/download/v${SBT_VERSION}/sbt-${SBT_VERSION}.tgz" \
        -o /tmp/sbt.tgz \
    && tar -xzf /tmp/sbt.tgz -C /opt \
    && ln -s /opt/sbt/bin/sbt /usr/local/bin/sbt \
    && rm -f /tmp/sbt.tgz

# Serena 1.7.0 bootstraps Metals with Coursier; it requires `cs` (or
# `coursier`) on PATH. Pin the launcher release for reproducibility.
ARG COURSIER_VERSION=2.1.24
RUN curl -fsSL "https://github.com/coursier/coursier/releases/download/v${COURSIER_VERSION}/cs-x86_64-pc-linux.gz" \
        -o /tmp/cs.gz \
    && gunzip -c /tmp/cs.gz > /usr/local/bin/cs \
    && chmod 0755 /usr/local/bin/cs \
    && rm -f /tmp/cs.gz

RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir \
        'serena-agent==1.7.0' \
        'uv==0.10.9'
ENV PATH="/opt/serena/bin:${PATH}"

# The native launcher does not read JAVA_TOOL_OPTIONS. Forward proxy settings
# with Coursier's supported -J-D properties before bootstrapping Metals.
RUN mkdir -p /usr/local/libexec && mv /usr/local/bin/cs /usr/local/libexec/coursier
COPY serena/coursier.py /usr/local/bin/cs
RUN chmod +x /usr/local/bin/cs

# Configuration and the project index live outside /source. The global config
# carries the Scala/Elm language-server settings and the disabled tools.
COPY serena/serena_config.yml /root/.serena/serena_config.yml

WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Targets of the tracked symlinks in the source tree. They must exist before the
# read-only bind mount is used, otherwise Metals/Elm LS cannot create their state.
RUN mkdir -p /var/lib/wcs/serena/metals /var/lib/wcs/serena/elm-stuff

# Prewarm ELM_HOME (~/.elm) with the exact dependency sets of both Elm projects
# in the snapshot. This is required because modules/webapp/elm.json lists
# "target/elm-src", a generated source directory that does not exist in the
# source snapshot; `elm make` therefore aborts with MISSING SOURCE DIRECTORY
# before downloading anything. The language server's own elm make hits the same
# error (it is swallowed by elm-language-server), so the packages must already
# be present. Writable copies are used only inside the build; /source stays
# read-only and no generated source directory is added to the branch.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    set -eu; \
    rm -rf /tmp/elm-warm; \
    mkdir -p /tmp/elm-warm/webapp/src/main/elm \
             /tmp/elm-warm/webapp/target/elm-src \
             /tmp/elm-warm/website/elm; \
    cp /source/modules/webapp/elm.json /tmp/elm-warm/webapp/elm.json; \
    cp /source/website/elm.json /tmp/elm-warm/website/elm.json; \
    (cd /tmp/elm-warm/webapp && elm make >/dev/null 2>&1 || true); \
    (cd /tmp/elm-warm/website && elm make >/dev/null 2>&1 || true); \
    test -d /root/.elm/0.19.1/packages/elm/core/1.0.5; \
    test -d /root/.elm/0.19.1/packages/elm/html/1.0.0; \
    rm -rf /tmp/elm-warm

# Scala: warm Metals (Coursier bootstrap, JVM caches, .metals H2 database) and
# index the whole project, then prove the same symbol resolves without network.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    set -eu; \
    P="${https_proxy:-${HTTPS_PROXY:-}}"; \
    if [ -n "$P" ]; then \
        H="${P#*://}"; H="${H#*@}"; H="${H%%/*}"; \
        PH="${H%:*}"; PP="${H##*:}"; \
        if [ "$PH" = "$H" ]; then PP=80; fi; \
        export JAVA_TOOL_OPTIONS="-Dhttp.proxyHost=${PH} -Dhttp.proxyPort=${PP} -Dhttps.proxyHost=${PH} -Dhttps.proxyPort=${PP} -Dhttp.nonProxyHosts=localhost|127.0.0.1"; \
    fi; \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        modules/common/src/main/scala/docspell/common/AccountId.scala \
        AccountId \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-scala-warm.json
RUN --network=none --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        modules/common/src/main/scala/docspell/common/AccountId.scala \
        AccountId \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-scala.json

# Elm: index the project with the system-installed elm-language-server and Elm
# compiler, then repeat the same symbol query offline. The online Scala run
# above already starts the Elm server because the probe indexes every language
# in the project; these runs explicitly verify the Elm symbol.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        modules/webapp/src/main/elm/Comp/ShareMail.elm \
        setMailInfo \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-elm-warm.json
RUN --network=none --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        modules/webapp/src/main/elm/Comp/ShareMail.elm \
        setMailInfo \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-elm.json

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
