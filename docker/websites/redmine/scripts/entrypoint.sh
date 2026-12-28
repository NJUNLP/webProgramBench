#!/bin/sh
# Redmine 7.0.0 container entrypoint.
#
# Order: explicit PostgreSQL configuration -> migrations -> idempotent native
# initial-state data -> exec the native web server. The application never runs
# as root: named volumes and database.yml are prepared here, then every Rails
# command runs through gosu as the redmine user.
set -eu
cd /usr/src/redmine

# The official image's entrypoint falls back to sqlite3 when REDMINE_DB_* is
# absent and always runs migrations itself. This site replaces it with an
# explicit PostgreSQL configuration built from the Compose parameters.
cat > config/database.yml <<EOF
production:
  adapter: postgresql
  host: "${DATABASE_HOST:-database}"
  port: ${DATABASE_PORT:-5432}
  database: "${DATABASE_NAME:-website}"
  username: "${DATABASE_USER:-website}"
  password: "${DATABASE_PASSWORD:-website}"
  encoding: utf8
EOF
chown redmine:redmine config/database.yml

# Named volumes are created root-owned on first use. files/ holds uploads and
# derived attachment caches; scan it only while its owner is still wrong, as
# the official image does, so later starts do not rescan large attachment
# trees. log/, tmp/ and public/assets are writable image directories.
mkdir -p files log tmp/pids public/assets
if [ "$(stat -c '%U:%a' files)" != 'redmine:755' ]; then
  chown -R redmine:redmine files
  chmod 755 files
fi
chown -R redmine:redmine log tmp public/assets
rm -f tmp/pids/server.pid

# 1. Schema migrations (idempotent).
gosu redmine bundle exec rake db:migrate

# 2. Native default dictionaries: Manager/Developer/Reporter roles, built-in
#    Non member/Anonymous, trackers, issue statuses, priorities, document
#    categories, time entry activities and the default query. With
#    REDMINE_LANG set the task never prompts; when data already exists it
#    prints "Some configuration data is already loaded." and exits 0.
gosu redmine env REDMINE_LANG=en bundle exec rake redmine:load_default_data

# 3. Idempotent initial state: only the untouched installer default admin is
#    converted to the public test account and first-boot settings are seeded.
gosu redmine bundle exec rails runner /opt/wcs/initialize.rb

# 4. Native server process (Puma) as the unprivileged application user.
exec gosu redmine "$@"
