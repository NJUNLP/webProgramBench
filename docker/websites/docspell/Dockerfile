# syntax=docker/dockerfile:1.4
# Docspell 0.44.0-SNAPSHOT (Scala/Elm). One application image serves both the
# restserver (website entry, internal port 80) and the joex worker (7878).
# The upstream Universal package ships conf/docspell-{server,joex}.conf, which
# is loaded via -Dconfig.file and would override every DOCSPELL_* environment
# variable. Both files are removed in the build stage below.

FROM node:24-bookworm-slim AS node

FROM ubuntu:24.04 AS build

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    SBT_OPTS="-Xmx6G -Xss8M -XX:MaxMetaspaceSize=2G -Dsbt.supershell=false -Dsbt.color=false"

# Use a reachable Ubuntu mirror while respecting the caller's build proxy.
RUN sed -i 's|http://archive.ubuntu.com/ubuntu/|http://mirrors.ustc.edu.cn/ubuntu/|g; s|http://security.ubuntu.com/ubuntu/|http://mirrors.ustc.edu.cn/ubuntu/|g' /etc/apt/sources.list.d/ubuntu.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
      bash \
      ca-certificates \
      curl \
      git \
      libatomic1 \
      libgmp10 \
      libstdc++6 \
      openjdk-17-jdk-headless \
      procps \
      unzip \
      xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Reuse the locally cached Node image instead of installing a second one from
# apt; the npm CLI is needed for Tailwind and the webapp asset pipeline.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

ARG SBT_VERSION=1.11.7
RUN curl -fsSL "https://github.com/sbt/sbt/releases/download/v${SBT_VERSION}/sbt-${SBT_VERSION}.tgz" \
        -o /tmp/sbt.tgz \
    && tar -xzf /tmp/sbt.tgz -C /opt \
    && ln -s /opt/sbt/bin/sbt /usr/local/bin/sbt \
    && rm -f /tmp/sbt.tgz

ARG ELM_VERSION=0.19.1
RUN curl -fsSL "https://github.com/elm/compiler/releases/download/${ELM_VERSION}/binary-for-linux-64-bit.gz" \
        -o /tmp/elm.gz \
    && gunzip -c /tmp/elm.gz > /usr/local/bin/elm \
    && chmod 0755 /usr/local/bin/elm \
    && rm -f /tmp/elm.gz

WORKDIR /build
COPY src/ /build/

# The source branch keeps Serena cache symlinks (.metals and elm-stuff) so the
# read-only analysis mount can still write language-server state. The
# application build must not follow them; use a real local elm-stuff instead.
RUN rm -rf /build/.metals /build/modules/webapp/elm-stuff \
    && mkdir -p /build/modules/webapp/elm-stuff

# .dockerignore removes the source checkout's .git directory. sbt-git and
# BuildInfo still need a repository, so create a synthetic snapshot commit
# inside the build layer only.
RUN git init -q \
    && git config user.name "WCS build" \
    && git config user.email "wcs@example.invalid" \
    && git add -A \
    && git commit -qm "docspell snapshot"

# package.json does not list the PostCSS packages referenced by
# modules/webapp/postcss.config.js; install them without changing source.
RUN cd modules/webapp \
    && npm install --no-audit --no-fund \
    && npm install --no-save --no-audit --no-fund \
        postcss postcss-import autoprefixer cssnano

ENV PATH="/build/modules/webapp/node_modules/.bin:${PATH}"

# "make" enables Production Elm/CSS, runs openapiCodegen and Test/compile.
# "make-zip" produces the two Universal packages consumed by the runtime stage.
# sbt opens a directory watcher while loading the build. Several sites build
# concurrently as root on this host, and the per-UID fs.inotify.max_user_instances
# budget is easily exhausted by that shared root watcher pool. Run the build as
# the image's non-root user so its watcher budget is separate; caches stay on
# the same BuildKit cache ids, only their in-container locations move.
RUN --mount=type=cache,id=wcs-docspell-coursier,target=/home/ubuntu/.cache/coursier \
    --mount=type=cache,id=wcs-docspell-ivy,target=/home/ubuntu/.ivy2 \
    --mount=type=cache,id=wcs-docspell-sbt,target=/home/ubuntu/.sbt \
    --mount=type=cache,id=wcs-docspell-elm,target=/home/ubuntu/.elm \
    set -eu; \
    chown -R ubuntu:ubuntu /build \
        /home/ubuntu/.cache /home/ubuntu/.ivy2 /home/ubuntu/.sbt /home/ubuntu/.elm; \
    P="${https_proxy:-${HTTPS_PROXY:-}}"; \
    if [ -n "$P" ]; then \
        H="${P#*://}"; H="${H#*@}"; H="${H%%/*}"; \
        PH="${H%:*}"; PP="${H##*:}"; \
        export JAVA_TOOL_OPTIONS="-Dhttp.proxyHost=${PH} -Dhttp.proxyPort=${PP} -Dhttps.proxyHost=${PH} -Dhttps.proxyPort=${PP} -Dhttp.nonProxyHosts=localhost|127.0.0.1"; \
    fi; \
    su ubuntu -s /bin/sh -c "cd /build && HOME=/home/ubuntu PATH='$PATH' JAVA_TOOL_OPTIONS='${JAVA_TOOL_OPTIONS:-}' sbt -batch make make-zip"

RUN mkdir -p /opt/docspell \
    && unzip -q modules/restserver/target/universal/docspell-restserver-*.zip -d /opt/docspell \
    && unzip -q modules/joex/target/universal/docspell-joex-*.zip -d /opt/docspell \
    && mv /opt/docspell/docspell-restserver-* /opt/docspell/restserver \
    && mv /opt/docspell/docspell-joex-* /opt/docspell/joex \
    && chmod 0755 /opt/docspell/restserver/bin/* /opt/docspell/joex/bin/* \
    && rm -f /opt/docspell/restserver/conf/docspell-server.conf \
             /opt/docspell/joex/conf/docspell-joex.conf

FROM ubuntu:24.04 AS target

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    TZ=UTC

RUN sed -i 's|http://archive.ubuntu.com/ubuntu/|http://mirrors.ustc.edu.cn/ubuntu/|g; s|http://security.ubuntu.com/ubuntu/|http://mirrors.ustc.edu.cn/ubuntu/|g' /etc/apt/sources.list.d/ubuntu.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      fonts-dejavu \
      fonts-droid-fallback \
      fonts-freefont-ttf \
      fonts-noto-core \
      ghostscript \
      jq \
      ocrmypdf \
      openjdk-21-jre \
      pngquant \
      postgresql-client \
      python3 \
      python3-venv \
      python3-yaml \
      qpdf \
      tesseract-ocr \
      tesseract-ocr-all \
      tzdata \
      unpaper \
      unzip \
      weasyprint \
    && rm -rf /var/lib/apt/lists/*

# joex calls the unoconvert CLI client. The client only speaks XML-RPC to the
# separate unoserver sidecar and does not need LibreOffice or python3-uno here.
RUN python3 -m venv /opt/unoconvert \
    && /opt/unoconvert/bin/pip install --no-cache-dir "unoserver==3.7" \
    && ln -s /opt/unoconvert/bin/unoconvert /usr/local/bin/unoconvert

COPY --from=build /opt/docspell /opt/docspell
COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/

RUN find /opt/wcs -maxdepth 1 -name '*.sh' -exec chmod 0755 {} +

ENV PATH="/opt/docspell/restserver/bin:/opt/docspell/joex/bin:${PATH}"

EXPOSE 80 7878
