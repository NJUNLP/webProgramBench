# syntax=docker/dockerfile:1
# Analysis runtime is independent of the application runtime: the website runs
# on JDK 17 (Java 11 bytecode), while this image uses JDK 21 and Serena's
# native Eclipse JDT LS support. The application image itself never installs
# Serena or its language tooling.
FROM ubuntu:24.04

# Serena 1.7.0 drives Eclipse JDT LS. Its default vscode-java mode downloads a
# platform-specific VSIX bundle (JDT LS + bundled JRE 21 + Lombok) and a Gradle
# distribution during the first probe below. JDK 21 is installed here so the
# analysis image also has a conventional JDK toolchain (JDT LS requires JDK 21+).
# The build host reaches the Ubuntu archive through an HTTP proxy that
# intermittently drops connections on large package sets. Keep apt's archives
# and lists in BuildKit cache mounts and retry the install: every attempt keeps
# what it already downloaded. Neither cache mount is committed to the image.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    sed -i \
        -e 's|http://archive.ubuntu.com/ubuntu|http://mirrors.ustc.edu.cn/ubuntu|g' \
        -e 's|http://security.ubuntu.com/ubuntu|http://mirrors.ustc.edu.cn/ubuntu|g' \
        /etc/apt/sources.list.d/ubuntu.sources \
    && bash -c 'set -eu; \
      apt-get -o Acquire::Retries=10 -o Acquire::http::Timeout=60 -o Acquire::http::Pipeline-Depth=0 update; \
      for attempt in 1 2 3 4 5 6 7 8; do \
        if apt-get -o Acquire::Retries=10 -o Acquire::http::Timeout=60 -o Acquire::http::Pipeline-Depth=0 \
             install -y --no-install-recommends \
             build-essential ca-certificates curl git openjdk-21-jdk-headless \
             python3.12 python3.12-venv unzip; then \
          exit 0; \
        fi; \
        echo "apt install attempt ${attempt} failed; retrying with cached archives" >&2; \
      done; \
      exit 1'
ENV JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64
ENV PATH="$JAVA_HOME/bin:/opt/serena/bin:$PATH"

RUN --mount=type=cache,target=/root/.cache/pip \
    python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --retries 10 --timeout 60 'serena-agent==1.7.0'

# Serena configuration and all caches stay outside /source.
COPY serena/serena_config.yml /root/.serena/serena_config.yml

WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml
COPY serena/entrypoint.py /opt/wcs/serena-entrypoint.py

# The default vscode-java mode fetches a Gradle distribution and a
# platform-specific VSIX from GitHub release assets. The build network's proxy
# answers those asset downloads with HTTP 504, so fetch the same artifacts from
# mirrors and verify them against the SHA-256 values pinned in solidlsp's
# downloaded_dependency_hashes.json. Extract them into the exact layout the
# dependency provider checks, so the warm-up probe performs no downloads.
ARG GRADLE_URL=https://mirrors.cloud.tencent.com/gradle/gradle-8.14.2-bin.zip
ARG GRADLE_SHA256=7197a12f450794931532469d4ff21a59ea2c1cd59a3ec3f89c035c3c420a6999
ARG VSCODE_JAVA_URL=https://gh-proxy.com/https://github.com/redhat-developer/vscode-java/releases/download/v1.54.0/java-linux-x64-1.54.0-923.vsix
ARG VSCODE_JAVA_SHA256=9d4b15da54e25a0192f9bac073f086c015397d3676623b68dbf83a5dbaf5132b
RUN set -eu; \
    resources=/root/.serena/language_servers/static/EclipseJDTLS; \
    mkdir -p "$resources"; \
    tmp="$(mktemp -d)"; \
    curl -fsSL --retry 5 --retry-delay 5 -o "$tmp/gradle.zip" "$GRADLE_URL"; \
    printf '%s  %s\n' "$GRADLE_SHA256" "$tmp/gradle.zip" | sha256sum -c -; \
    unzip -q "$tmp/gradle.zip" -d "$resources"; \
    test -x "$resources/gradle-8.14.2/bin/gradle"; \
    curl -fsSL --retry 5 --retry-delay 5 -o "$tmp/vscode-java.vsix" "$VSCODE_JAVA_URL"; \
    printf '%s  %s\n' "$VSCODE_JAVA_SHA256" "$tmp/vscode-java.vsix" | sha256sum -c -; \
    unzip -q "$tmp/vscode-java.vsix" -d "$resources/vscode-java-1.54.0-923"; \
    test -f "$resources/vscode-java-1.54.0-923/extension/server/config_linux/config.ini"; \
    test -x "$resources/vscode-java-1.54.0-923/extension/jre/21.0.10-linux-x86_64/bin/java"; \
    test -f "$resources/vscode-java-1.54.0-923/extension/lombok/lombok-1.18.39-4050.jar"; \
    test -f "$resources/vscode-java-1.54.0-923/extension/server/plugins/org.eclipse.equinox.launcher_1.7.100.v20251111-0406.jar"; \
    rm -rf "$tmp"

# Warm the real Java symbol index over the source snapshot while the network is
# available (downloads JDT LS/JRE/Gradle, imports the Maven projects, indexes
# all Java files and saves the Serena cache), then prove the same symbol
# resolves from the saved state with networking disabled.
# The Maven importer (m2e) writes each module's build output to <module>/target
# inside the project root; a read-only bind mount makes the import fail with
# "Parent of resource ... is marked as read-only", which leaves every project in
# WARNING state and yields no symbols (and, worse, caches 373 empty entries).
# The warm-up therefore mounts the source read-write. This only touches the
# BuildKit snapshot: the source tree in the image is not modified, and the
# runtime mount stays read-only (the offline validation below proves the saved
# workspace serves symbols from a read-only /source without target dirs).
# SecurityService is a real class in the Airsonic service layer. The proxy can
# drop long downloads (JDT LS/JRE/Gradle); retry while keeping already fetched
# language-server files in the image layer.
RUN --mount=type=bind,source=src,target=/source,rw \
    bash -c 'trap "rm -f /root/.m2/settings.xml" EXIT; \
    for attempt in 1 2 3 4 5; do \
      if /opt/serena/bin/python /opt/wcs/serena-entrypoint.py /opt/serena/bin/python /opt/wcs/probe-serena.py /source airsonic-main/src/main/java/org/airsonic/player/service/SecurityService.java SecurityService; then \
        exit 0; \
      fi; \
      echo "serena warm-up attempt ${attempt} failed; retrying" >&2; \
      sleep 10; \
    done; \
    exit 1'
RUN --network=none --mount=type=bind,source=src,target=/source \
    bash -c 'trap "rm -f /root/.m2/settings.xml" EXIT; \
    /opt/serena/bin/python /opt/wcs/serena-entrypoint.py /opt/serena/bin/python /opt/wcs/probe-serena.py /source airsonic-main/src/main/java/org/airsonic/player/service/SecurityService.java SecurityService'

EXPOSE 9121
ENTRYPOINT ["/opt/serena/bin/python", "/opt/wcs/serena-entrypoint.py"]
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
