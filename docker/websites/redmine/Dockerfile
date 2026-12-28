# syntax=docker/dockerfile:1
#
# Redmine 7.0.0 runtime image.
#
# The base digest is the exact image the deployment directory was built and
# verified from (Ruby 4.0.6, Rails 8.1.3, Debian 13). The packaged application
# shipped inside it is removed and replaced by the source snapshot in ./src.
#
# scripts/Gemfile.lock pins pg 1.6.3 and puma 8.0.2. scripts/Gemfile.local
# adds Puma to the runtime dependencies.
FROM redmine@sha256:966156b9feff91511fb022b3fb5c1059c303e1c26f40baa670257c5fde0de2c7 AS target

# curl: container health check.
# postgresql-client: psql-based schema export from PostgreSQL system catalogs.
# libcap2-bin: setcap below, so the non-root redmine user can bind port 80.
# pandoc: native DOCX/ODT attachment preview, same pin as the deployment image.
RUN apt-get update \
 && apt-get install -y --no-install-recommends --no-upgrade \
      curl \
      postgresql-client \
      libcap2-bin \
      pandoc=3.1.11.1+ds-2 \
      pandoc-data=3.1.11.1-3 \
 && rm -rf /var/lib/apt/lists/*

# Build from the pristine source snapshot, not from the application that the
# official base image ships under /usr/src/redmine.
RUN rm -rf /usr/src/redmine && mkdir -p /usr/src/redmine
WORKDIR /usr/src/redmine
COPY --chown=redmine:redmine src/ ./
COPY --chown=redmine:redmine scripts/Gemfile.lock scripts/Gemfile.local ./

ENV BUNDLE_FROZEN=true
# The Gemfile selects the database adapter from config/database.yml while
# bundling. Write a temporary PostgreSQL configuration, bundle from the gems
# already present in the pinned base, precompile assets, then remove it: the
# runtime entrypoint always regenerates an explicit postgresql database.yml.
RUN printf 'production:\n  adapter: postgresql\n  host: 127.0.0.1\n  database: redmine\n' > config/database.yml \
 && bundle install --local \
 && mkdir -p files log tmp/pids public/assets \
 && SECRET_KEY_BASE_DUMMY=1 bundle exec rake assets:precompile \
 && rm -f config/database.yml \
 && chown -R redmine:redmine /usr/src/redmine

# The container starts as root so it can own named volumes and write
# database.yml, then drops to redmine before running Rails. Linux does not
# apply cap_add to a non-root process, so the capability is attached to the
# Ruby interpreter itself; the application must not run as root.
RUN setcap cap_net_bind_service=+ep /usr/local/bin/ruby

# Outgoing mail: Mailu accepts unauthenticated plaintext SMTP on mail.test:25.
# This file is evaluated as ERB by Redmine at boot, so the values stay
# overridable from Compose without baking a second configuration copy.
COPY --chown=redmine:redmine scripts/configuration.yml config/configuration.yml

# Adapter scripts, byte-identical initial-state inputs and the shared native
# export tools (Journey route export, exclusion filter, PostgreSQL catalogs).
COPY --chown=root:root scripts/ /opt/wcs/
COPY --chown=root:root input/ /opt/wcs/input/
COPY --from=endpoint-tools /export.rb /filter.rb /schema.sh /schema.sql /opt/wcs/endpoint-tools/
# The shared schema.sh/filter.py resolve their tools through /opt/wcs/tools.
# /exports is deliberately not created at build time: an image-layer directory
# cannot be renamed/exchanged on overlayfs (redirect_dir is off, so
# renameat2(RENAME_EXCHANGE) and rename(2) both return EXDEV). export.sh
# creates it in the container's writable layer, which supports the one-shot
# atomic bundle exchange.
RUN chmod +x /opt/wcs/entrypoint.sh /opt/wcs/export.sh /opt/wcs/export-schema /opt/wcs/publish-exports.py \
 && ln -s /opt/wcs/endpoint-tools /opt/wcs/tools

ENV RAILS_ENV=production \
    RACK_ENV=production \
    RAILS_SERVE_STATIC_FILES=true \
    RAILS_LOG_TO_STDOUT=true

EXPOSE 80
ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
CMD ["bundle", "exec", "rails", "server", "-b", "0.0.0.0", "-p", "80"]
