# syntax=docker/dockerfile:1
FROM ubuntu:24.04@sha256:68ee22004a9109b44973313b02ff7b1de250f1de0f5ecb628d73f579aaff33ac

# Ubuntu supplies precompiled Python 3.12; website language tools belong to the website.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git unzip xz-utils python3.12 python3.12-venv \
    fonts-liberation fonts-noto-cjk \
    libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 \
    libcairo2 libcups2t64 libdbus-1-3 libdrm2 libgbm1 libglib2.0-0t64 \
    libgtk-3-0t64 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 \
    libxcomposite1 libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2 \
    && rm -rf /var/lib/apt/lists/*

ARG UV_VERSION=0.13.1
RUN curl -fsSL "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz" \
    | tar -xz -C /usr/local/bin --strip-components=1 --wildcards '*/uv' '*/uvx' \
    && uv --version

ARG NODE_VERSION=24.22.0
RUN curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
    | tar -xJ -C /usr/local --strip-components=1 \
    && node --version && npm --version

ARG OPENCODE_VERSION=2.1.2
RUN curl -fsSL "https://registry.npmjs.org/@opencode/cli-linux-x64/-/cli-linux-x64-${OPENCODE_VERSION}.tgz" \
    | tar -xz -C /usr/local/bin --strip-components=2 package/bin/opencode \
    && opencode --version

ARG CHROME_VERSION=155.0.8059.84
RUN curl -fsSL "https://storage.googleapis.com/chrome-for-testing-public/${CHROME_VERSION}/linux64/chrome-linux64.zip" -o /tmp/chrome.zip \
    && unzip -q /tmp/chrome.zip -d /opt \
    && rm /tmp/chrome.zip \
    && ln -s /opt/chrome-linux64/chrome /usr/local/bin/google-chrome \
    && google-chrome --version

ARG DEVTOOLS_VERSION=1.11.0
RUN PUPPETEER_SKIP_DOWNLOAD=1 npm install --global "chrome-devtools-mcp@${DEVTOOLS_VERSION}" \
    && npm cache clean --force \
    && chrome-devtools-mcp --version \
    && test -x /usr/local/bin/chrome-devtools

COPY requirements.lock.txt /tmp/requirements.lock.txt
RUN uv venv --python /usr/bin/python3.12 /opt/ground \
    && uv pip sync --python /opt/ground/bin/python --require-hashes /tmp/requirements.lock.txt \
    && uv cache clean && rm /tmp/requirements.lock.txt
ENV PATH="/opt/ground/bin:${PATH}"
RUN python3 -c 'import sys; assert sys.version_info[:2] == (3, 12); import bs4, fastapi, lxml, mcp, networkx, psycopg2, pymysql, sqlalchemy, uvicorn, yaml'
ENV NODE_USE_ENV_PROXY=1
ENV HOME=/workspace TMPDIR=/tmp XDG_CACHE_HOME=/workspace/.cache XDG_CONFIG_HOME=/workspace/.config

# Keep a usable unprivileged default for direct docker run as well as Compose.
# Managed Compose selects the invoking host UID/GID at render time.
RUN install -d -o ubuntu -g ubuntu /workspace

LABEL org.opencontainers.image.title="WCS Testsuite ground" \
    org.opencontainers.image.version="0.1.0"
WORKDIR /workspace
USER ubuntu:ubuntu
CMD ["sleep", "infinity"]
