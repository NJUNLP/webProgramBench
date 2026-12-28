# syntax=docker/dockerfile:1
# Airsonic-Advanced is a Spring Boot 2.5 / Spring MVC WAR application. The
# upstream release build compiles the JSPs and packages the WAR with Maven and
# JDK 11, while the official runtime image uses a JDK 17 JRE.
FROM maven:3.8.6-eclipse-temurin-11 AS build
# Maven does not read HTTP_PROXY itself; translate the Docker proxy build args
# into the Java proxy properties that Maven's HTTP transport honours. The
# source .mvn/settings.xml still supplies the unblocked 4thline mirror.
ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy
WORKDIR /build/src
# The offline test library is not application source: keeping it out of this
# copy lets Maven stay cached when only test media changes.
COPY --exclude=test_media/library src/ ./
RUN --mount=type=cache,target=/root/.m2 \
    set -eu; \
    proxy_opt() { \
        scheme="$1"; value="$2"; \
        value="${value#*://}"; \
        value="${value##*@}"; \
        host="${value%%:*}"; \
        case "$value" in \
            *:*) rest="${value#*:}"; port="${rest%%/*}" ;; \
            *) if [ "$scheme" = "https" ]; then port=443; else port=80; fi ;; \
        esac; \
        [ -n "$host" ] && printf -- '-D%s.proxyHost=%s -D%s.proxyPort=%s' "$scheme" "$host" "$scheme" "$port"; \
    }; \
    proxy_opts=""; \
    http_proxy_value="${HTTP_PROXY:-${http_proxy:-}}"; \
    https_proxy_value="${HTTPS_PROXY:-${https_proxy:-}}"; \
    if [ -z "$http_proxy_value" ]; then http_proxy_value="$https_proxy_value"; fi; \
    if [ -z "$https_proxy_value" ]; then https_proxy_value="$http_proxy_value"; fi; \
    if [ -n "$http_proxy_value" ]; then \
        proxy_opts="$proxy_opts $(proxy_opt http "$http_proxy_value")"; \
    fi; \
    if [ -n "$https_proxy_value" ]; then \
        proxy_opts="$proxy_opts $(proxy_opt https "$https_proxy_value")"; \
    fi; \
    echo "Maven proxy options:${proxy_opts}"; \
    MAVEN_OPTS="${MAVEN_OPTS:-}${proxy_opts}" mvn -B -ntp \
        -Dmaven.wagon.http.retryHandler.count=5 \
        -Dmaven.wagon.httpconnectionManager.ttlSeconds=120 \
        -Dmaven.test.skip=true \
        -Dcheckstyle.skip=true \
        -Dpmd.skip=true \
        -Ddependency-check.skip=true \
        package

# Extract the WAR in a JDK stage; the JRE runtime image has no jar tool.
FROM build AS war
RUN mkdir -p /app && cd /app && jar -xf /build/src/airsonic-main/target/airsonic.war

FROM eclipse-temurin:17.0.5_8-jre-jammy AS target
LABEL description="Airsonic-Advanced is a free, web-based media streamer, providing ubiquitous access to your music." \
      url="https://github.com/airsonic-advanced/airsonic-advanced"

# The application process runs as a fixed non-root UID: a root-owned container
# shares the host root inotify instance budget, which PathWatcherService exhausts.
# The entrypoint starts as root only to chown the named volumes, then drops to
# this user with gosu before running the native launcher.
ENV AIRSONIC_DIR=/var \
    AIRSONIC_PORT=80 \
    CONTEXT_PATH=/ \
    UPNP_PORT=4041 \
    AIRSONIC_UID=12345 \
    AIRSONIC_GID=12345 \
    JAVA_OPTS="-Xmx512m -XX:MaxMetaspaceSize=256m" \
    TZ=UTC \
    LANG=C.UTF-8

# The build host reaches the Ubuntu archive through an HTTP proxy that
# intermittently drops connections on this ~200 MB package set. Keep apt's
# archives and lists in BuildKit cache mounts and retry the install: every
# attempt keeps what it already downloaded. Neither cache mount is committed
# to the image, so it stays equivalent to cleaning /var/lib/apt/lists.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    sed -i \
        -e 's|http://archive.ubuntu.com/ubuntu|http://mirrors.ustc.edu.cn/ubuntu|g' \
        -e 's|http://security.ubuntu.com/ubuntu|http://mirrors.ustc.edu.cn/ubuntu|g' \
        /etc/apt/sources.list \
    && bash -c 'set -eu; \
      apt-get -o Acquire::Retries=10 -o Acquire::http::Timeout=60 -o Acquire::http::Pipeline-Depth=0 update; \
      for attempt in 1 2 3 4 5 6 7 8; do \
        if apt-get -o Acquire::Retries=10 -o Acquire::http::Timeout=60 -o Acquire::http::Pipeline-Depth=0 \
             install -y --no-install-recommends \
             bash ca-certificates curl diffutils ffmpeg fonts-dejavu gosu lame \
             passwd postgresql-client python3 tzdata x264 x265 xmp; then \
          exit 0; \
        fi; \
        echo "apt install attempt ${attempt} failed; retrying with cached archives" >&2; \
      done; \
      exit 1'

RUN groupadd -g "${AIRSONIC_GID}" airsonic \
    && useradd -u "${AIRSONIC_UID}" -g "${AIRSONIC_GID}" -M -d "${AIRSONIC_DIR}/airsonic" -s /bin/bash airsonic

WORKDIR ${AIRSONIC_DIR}
COPY --from=war /app /app
COPY src/install/docker/run.sh /usr/local/bin/run.sh
RUN chmod +x /usr/local/bin/run.sh

# Asset preparation and export tooling. export.sh is the site-specific exporter
# created in the next step; the shared endpoint tools provide filter/schema.
COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod +x /opt/wcs/*.sh

# Offline test library: licence-verified real recordings, films and images,
# plus a few synthesized tracks. It is seeded into the volumes on first start.
COPY src/test_media/library/ /opt/wcs/seed-library/

RUN mkdir -p "${AIRSONIC_DIR}/airsonic" "${AIRSONIC_DIR}/music" "${AIRSONIC_DIR}/music-extra" "${AIRSONIC_DIR}/playlists" "${AIRSONIC_DIR}/podcasts" \
    && chown -R "${AIRSONIC_UID}:${AIRSONIC_GID}" "${AIRSONIC_DIR}/airsonic" "${AIRSONIC_DIR}/music" "${AIRSONIC_DIR}/music-extra" "${AIRSONIC_DIR}/playlists" "${AIRSONIC_DIR}/podcasts"

EXPOSE 80
VOLUME ["/var/airsonic", "/var/music", "/var/music-extra", "/var/playlists", "/var/podcasts"]

ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
CMD ["/usr/local/bin/run.sh"]
