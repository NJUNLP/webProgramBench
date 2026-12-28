# syntax=docker/dockerfile:1
#
# TaskView Community 1.56.0 runtime images.
#
# The upstream repository only ships images that COPY a prebuilt dist/ directory
# (api/dockerfile, api/postgresql/dockerfile, web/dockerfile); dist/ is gitignored
# and the compilation lives in api/build-docker-api.sh and web/build-docker-web.sh.
# The stages below follow those two scripts inside the container:
#   deps       install the pnpm workspace with the committed lockfile
#   build-api  API bundle, migration bundle, production package.json/ecosystem
#   build-web  web bundles; vite build first (generates auto-imports.d.ts and
#              components.d.ts), then the full `pnpm build` that runs vue-tsc
#   api        Express API runtime (pm2-runtime, port 1401)
#   migration  one-shot database migration image
#   target     nginx SPA + same-origin reverse proxy to the API, port 80

FROM node:24.12.0-alpine AS deps
WORKDIR /src
RUN npm install --global pnpm@10.28.1
COPY src/package.json src/pnpm-lock.yaml src/pnpm-workspace.yaml src/.npmrc ./
COPY src/api/package.json api/package.json
COPY src/web/package.json web/package.json
COPY src/taskview-packages/taskview-api/package.json taskview-packages/taskview-api/package.json
COPY src/taskview-packages/taskview-db-schemas/package.json taskview-packages/taskview-db-schemas/package.json
COPY src/taskview-packages/capacitor-widget-bridge/package.json taskview-packages/capacitor-widget-bridge/package.json
COPY src/taskview-packages/taskview-mcp/package.json taskview-packages/taskview-mcp/package.json
RUN pnpm install --frozen-lockfile
COPY src/ ./

# Mirrors api/build-docker-api.sh (without the docker buildx step).
FROM deps AS build-api
WORKDIR /src/api
RUN pnpm run build:docker \
    && cp ./production.package.json ./dist/package.json \
    && cp ./production.ecosystem.config.js ./dist/ecosystem.config.js \
    && pnpm run build:migration \
    && mkdir -p ./dist-migration/taskview \
    && cp -R ./src/migrations/taskview/* ./dist-migration/taskview \
    && node ./commands/copy-migration-files.js
# Full TypeScript type check (tsc --noEmit, strict) over the upstream API
# program *and* the WCS adapter entry points below. Upstream 1.56.0 does not
# compile cleanly under its own lockfile, so the gate fails on any error that is
# not a recorded upstream error and on any error in wcs/ — see
# scripts/api-typecheck-baseline.txt for the reason of each accepted entry.
COPY scripts/initialize.ts scripts/export-endpoints.ts scripts/vite.config.wcs.mts ./wcs/
COPY scripts/tsconfig.wcs.json ./tsconfig.wcs.json
COPY scripts/typecheck-api.sh scripts/api-typecheck-baseline.txt ./wcs/
RUN sh ./wcs/typecheck-api.sh
# Bundle the adapter entry points against the API source into dist-wcs/.
RUN pnpm exec vite build --config ./wcs/vite.config.wcs.mts \
    && test -f ./dist-wcs/initialize.js \
    && test -f ./dist-wcs/export-endpoints.js

# Mirrors web/build-docker-web.sh. A clean checkout lacks the auto-import
# declaration files that the type check needs, so run the vite build once first
# and then the complete `pnpm build` (internal packages + vue-tsc + vite).
FROM deps AS build-web
WORKDIR /src/web
RUN pnpm run build:packages \
    && pnpm run build-only \
    && test -f auto-imports.d.ts \
    && test -f components.d.ts \
    && pnpm build

# api/dockerfile
FROM node:24.12.0-alpine AS api
# curl for the health check, psql for the schema export, python3 for the shared
# endpoint filter and the bundle validator.
RUN apk add --no-cache curl postgresql-client python3
RUN npm install --global pm2@7.1.1
WORKDIR /usr/src/app
COPY --from=build-api /src/api/dist .
RUN npm install --omit=dev && mkdir -p /usr/src/app/logs
COPY --from=build-api /src/api/dist-wcs /opt/wcs/
COPY --from=endpoint-tools /filter.py /schema.sh /schema.sql /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod +x /opt/wcs/*.sh
EXPOSE 1401
ENTRYPOINT ["/opt/wcs/entrypoint-api.sh"]

# api/postgresql/dockerfile
FROM node:24.12.0-alpine AS migration
RUN apk add --no-cache postgresql-client
WORKDIR /app-migration
COPY --from=build-api /src/api/postgresql/dist-migration/taskview ./taskview
COPY --from=build-api /src/api/postgresql/dist-migration/taskview-db-migration.js ./
COPY src/api/postgresql/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]

# web/dockerfile, plus the same-origin proxy to the API in scripts/nginx.conf.
FROM nginx:1.31.5-alpine AS target
RUN apk add --no-cache curl
COPY --from=build-web /src/web/dist /usr/share/nginx/html
COPY src/web/docker-runtime-config.sh /docker-entrypoint.d/40-taskview-runtime-config.sh
COPY scripts/nginx.conf /etc/nginx/conf.d/default.conf
RUN chmod +x /docker-entrypoint.d/40-taskview-runtime-config.sh
EXPOSE 80
