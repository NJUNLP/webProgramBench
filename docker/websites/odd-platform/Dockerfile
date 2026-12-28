# syntax=docker/dockerfile:1

# ODD Platform 0.29.0 runtime image, built from the pinned source snapshot in ./src.
#
# Upstream ships no Dockerfile: releases are produced by the Gradle Jib plugin from source.
# This file replays the same generation and packaging steps without calling the host Docker
# daemon:
#   ui-api  generates the TypeScript client with the exact openapi-generator-cli version used by
#           odd-platform-ui/generate.sh (7.2.0), from odd-platform-specification/openapi.yaml.
#   jooq    starts a local PostgreSQL 16 instance inside the build stage, applies every Flyway
#           migration with placeholderReplacement=false, then runs jOOQ GenerationTool with the
#           settings from odd-platform-api/build.gradle's jooqGenerate block.
#   ui      installs pnpm 9.12.3 on Node 24.13.0, runs the full frontend check (tsc --noEmit)
#           and the production Vite build; nothing is skipped.
#   api     builds :odd-platform-api:bootJar with the pinned Gradle 8.5 wrapper, skipping only the
#           two Docker-dependent upstream tasks (jooqDockerGenerate, buildUI), whose outputs are
#           produced by the stages above.
#   target  JRE 17 runtime with curl; the entrypoint derives the native LOGIN_FORM credentials and
#           execs the Spring Boot jar, which runs Flyway itself before serving on port 80.

# ---------------------------------------------------------------- ui-api
FROM openapitools/openapi-generator-cli:v7.2.0 AS ui-api

WORKDIR /work
# openapi.yaml resolves every schema/parameter/response through the relative ref
# ./components.yaml, so both files must sit in the same directory as the spec.
COPY src/odd-platform-specification/openapi.yaml ./odd-platform-specification/openapi.yaml
COPY src/odd-platform-specification/components.yaml ./odd-platform-specification/components.yaml
COPY src/odd-platform-ui/openapi-config.yaml ./odd-platform-ui/openapi-config.yaml
# Same generator, config and output directory as odd-platform-ui/generate.sh.
RUN java -jar /opt/openapi-generator/modules/openapi-generator-cli/target/openapi-generator-cli.jar \
        generate -c odd-platform-ui/openapi-config.yaml \
    && test -f odd-platform-ui/src/generated-sources/index.ts \
    && test -f odd-platform-ui/src/generated-sources/apis/GenaiApi.ts

# ---------------------------------------------------------------- jooq
FROM postgres:16-bookworm AS jooq

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

# Debian bookworm's default JDK is 17, matching the application runtime.
RUN apt-get update \
    && apt-get install -y --no-install-recommends openjdk-17-jdk-headless ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ENV JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64

WORKDIR /work/wpb-jooq-codegen
# The upstream Gradle wrapper, version catalog and buildSrc (which carries the official
# JooqGeneratorStrategy) are used unchanged so the generated classes match upstream.
COPY src/gradlew ./gradlew
COPY src/gradle/wrapper ./gradle/wrapper
COPY src/gradle/libs.versions.toml ./gradle/libs.versions.toml
COPY src/buildSrc ./buildSrc
COPY scripts/jooq-codegen/settings.gradle scripts/jooq-codegen/build.gradle ./
COPY src/odd-platform-api/src/main/resources/db/migration /work/odd-platform-api/src/main/resources/db/migration

RUN --mount=type=cache,id=wcs-odd-platform-gradle-jooq,target=/root/.gradle \
    set -eu; \
    chmod +x ./gradlew; \
    install -d -o postgres -g postgres /var/lib/postgresql/codegen; \
    gosu postgres initdb -D /var/lib/postgresql/codegen -U codegen -A trust >/dev/null; \
    gosu postgres pg_ctl -D /var/lib/postgresql/codegen \
        -o "-p 5432 -k /tmp -c listen_addresses=127.0.0.1" -w start; \
    trap 'gosu postgres pg_ctl -D /var/lib/postgresql/codegen -w stop >/dev/null 2>&1 || true' EXIT; \
    gosu postgres createdb -h 127.0.0.1 -p 5432 -U codegen codegen; \
    JOPTS=""; \
    P="${https_proxy:-${HTTPS_PROXY:-}}"; \
    if [ -n "$P" ]; then \
        H="${P#*://}"; H="${H#*@}"; H="${H%%/*}"; \
        PH="${H%:*}"; PP="${H##*:}"; \
        JOPTS="-Dhttp.proxyHost=${PH} -Dhttp.proxyPort=${PP} -Dhttps.proxyHost=${PH} -Dhttps.proxyPort=${PP} -Dhttp.nonProxyHosts=localhost|127.0.0.1"; \
    fi; \
    export JAVA_TOOL_OPTIONS="${JOPTS}"; \
    WPB_JDBC_URL=jdbc:postgresql://127.0.0.1:5432/codegen \
    WPB_DB_USER=codegen \
    WPB_DB_PASSWORD=codegen \
    WPB_API_DIR=/work/odd-platform-api \
        ./gradlew --no-daemon --console=plain wpbJooqGenerate; \
    test -d /work/odd-platform-api/build/generated-jooq/src/main/java

# ---------------------------------------------------------------- ui
FROM node:24.13.0-slim AS ui

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

WORKDIR /src
COPY src/odd-platform-ui/ ./odd-platform-ui/
COPY --from=ui-api /work/odd-platform-ui/src/generated-sources/ ./odd-platform-ui/src/generated-sources/

WORKDIR /src/odd-platform-ui
# CI=true skips the husky "prepare" hook, which needs a .git directory. It does not skip the
# type check or the Vite build below.
ENV CI=true
RUN --mount=type=cache,id=wcs-odd-platform-pnpm,target=/root/.local/share/pnpm/store \
    npm install -g pnpm@9.12.3 \
    && pnpm install
RUN pnpm exec tsc --noEmit \
    && pnpm run build-only \
    && test -f build/ui/index.html

# ---------------------------------------------------------------- api
FROM eclipse-temurin:17-jdk AS api

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

WORKDIR /src
COPY src/ /src/
COPY --from=ui-api /work/odd-platform-ui/src/generated-sources/ \
     /src/odd-platform-ui/src/generated-sources/
COPY --from=ui /src/odd-platform-ui/build/ui /src/odd-platform-ui/build/ui/
COPY --from=jooq /work/odd-platform-api/build/generated-jooq/src/main/java/ \
     /src/odd-platform-api/build/generated-jooq/src/main/java/
# The SPA is already built; the init script turns the node-plugin tasks into no-ops so
# :odd-platform-ui:jar still picks up build/ui (see the file for details).
COPY scripts/api-build.init.gradle /opt/wcs/api-build.init.gradle
# unzip lets the assertions below prove the UI jar really ships the Vite output.
RUN apt-get update \
    && apt-get install -y --no-install-recommends unzip \
    && rm -rf /var/lib/apt/lists/*

RUN --mount=type=cache,id=wcs-odd-platform-gradle-api,target=/root/.gradle \
    set -eu; \
    JOPTS=""; \
    P="${https_proxy:-${HTTPS_PROXY:-}}"; \
    if [ -n "$P" ]; then \
        H="${P#*://}"; H="${H#*@}"; H="${H%%/*}"; \
        PH="${H%:*}"; PP="${H##*:}"; \
        JOPTS="-Dhttp.proxyHost=${PH} -Dhttp.proxyPort=${PP} -Dhttps.proxyHost=${PH} -Dhttps.proxyPort=${PP} -Dhttp.nonProxyHosts=localhost|127.0.0.1"; \
    fi; \
    export JAVA_TOOL_OPTIONS="${JOPTS}"; \
    ./gradlew --no-daemon --console=plain \
        --init-script /opt/wcs/api-build.init.gradle \
        :odd-platform-api:bootJar \
        -x test \
        -x :odd-platform-api:jooqDockerGenerate \
        -x :odd-platform-ui:buildUI \
        -Pversion=0.29.0; \
    mkdir -p /out; \
    JAR=$(ls odd-platform-api/build/libs/odd-platform-api-*.jar | grep -v -- '-plain.jar' | head -n 1); \
    cp "$JAR" /out/odd-platform.jar; \
    jar tf /out/odd-platform.jar | grep -q 'BOOT-INF/lib/odd-platform-ui'; \
    jar tf /out/odd-platform.jar | grep -q 'BOOT-INF/classes/db/migration/'; \
    unzip -p /out/odd-platform.jar 'BOOT-INF/lib/odd-platform-ui*.jar' > /tmp/odd-platform-ui.jar; \
    unzip -l /tmp/odd-platform-ui.jar | grep -q 'static/index.html'; \
    unzip -l /tmp/odd-platform-ui.jar | grep -q 'static/assets/'

# ---------------------------------------------------------------- target
FROM eclipse-temurin:17-jre AS target

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

# curl backs the Compose health check; jq, psql, python3 and PyYAML serve the export bundle
# (schema from the PostgreSQL catalogs, routes from the live OpenAPI documents).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl jq python3 python3-yaml postgresql-client \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=api /out/odd-platform.jar /app/odd-platform.jar
# Share the framework-independent filter and PostgreSQL catalog exporter with the other sites.
COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
# The static contract is the independent second source used to prove the live inventory is complete.
# openapi.yaml references ./components.yaml relatively, so both are shipped side by side.
COPY src/odd-platform-specification/openapi.yaml /opt/wcs/specification/openapi.yaml
COPY src/odd-platform-specification/components.yaml /opt/wcs/specification/components.yaml
RUN chmod +x /opt/wcs/*.sh \
    && mkdir -p /data/attachments /var/lib/wcs-exports \
    && ln -s /var/lib/wcs-exports/current /exports

ENV SERVER_PORT=80
EXPOSE 80

# Migration, initialization and the native long-running process are handled here: credentials for
# the native LOGIN_FORM provider are derived first, then exec replaces the shell with the Spring
# Boot jar, whose Flyway startup applies the schema before the application starts serving.
ENTRYPOINT ["sh", "/opt/wcs/entrypoint.sh"]
