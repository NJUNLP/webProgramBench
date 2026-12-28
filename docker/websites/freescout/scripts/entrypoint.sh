#!/bin/sh
set -eu

# Every Laravel process runs as www-data so the files it writes (compiled
# views, file cache, sessions, logs, generated assets) keep a stable owner and
# the web server can rewrite them later. Only Apache itself starts as root, so
# it can bind port 80 and then drop its workers to www-data.
AS="runuser -u www-data --"

cd /var/www/html

# FreeScout rejects mailbox servers on private addresses unless the host or its
# resolved IP is listed in APP_REMOTE_HOST_WHITE_LIST. The experiment's Mailu
# lives on a per-experiment private address, so resolve it once and publish the
# exact IP to Apache and the queue worker. The value is not hard-coded because
# every rendered experiment gets a different address.
MAIL_HOST="${WCS_MAIL_HOST:-mail.test}"
MAIL_IP=""
for _ in $(seq 1 60); do
    MAIL_IP=$(getent ahostsv4 "$MAIL_HOST" 2>/dev/null | awk 'NR==1{print $1}')
    [ -n "$MAIL_IP" ] && break
    sleep 1
done
if [ -n "$MAIL_IP" ]; then
    export APP_REMOTE_HOST_WHITE_LIST="$MAIL_HOST${APP_REMOTE_HOST_WHITE_LIST:+,$APP_REMOTE_HOST_WHITE_LIST},$MAIL_IP"
    echo "trusted mailbox host: $MAIL_HOST -> $MAIL_IP"
else
    echo "warning: could not resolve $MAIL_HOST; mailbox SMTP validation will reject it" >&2
fi

mkdir -p \
    storage/app/public/js \
    storage/framework/cache/data \
    storage/framework/sessions \
    storage/framework/views \
    storage/logs \
    bootstrap/cache

# Repair ownership left behind by earlier runs that executed PHP as root
# (pre-existing cache, logs and generated assets). Idempotent; keeps working
# when an older named volume is reused with the fixed image.
chown -R www-data:www-data \
    storage \
    bootstrap/cache \
    public/js \
    public/css/builds \
    public/modules \
    Modules
chmod -R 775 storage bootstrap/cache

$AS php artisan migrate --force
$AS php /opt/wcs/initialize.php
$AS php artisan freescout:build

# Replies and notifications are queued in the database. The application asks
# workers to restart when mailbox settings change (queueWorkerRestart), so the
# worker runs in a loop instead of once. The redirect runs inside the
# www-data shell so the log file is owned by the same user as the worker.
#
# Upstream starts the worker from the scheduler with the instance identifier
# appended to the queue list, and the admin status page decides whether a
# worker is running by looking for that identifier in the process list. Use
# the same convention so the status page reports the worker correctly.
WORKER_QUEUE="emails,default"
if [ -n "${APP_KEY:-}" ]; then
    WORKER_QUEUE="$WORKER_QUEUE,$(printf '%s' "$APP_KEY" | md5sum | cut -d' ' -f1)"
fi
(
    while true; do
        $AS sh -c "exec php artisan queue:work --queue='$WORKER_QUEUE' --sleep=2 --tries=1 --timeout=1800 >> storage/logs/queue-jobs.log 2>&1" || true
        sleep 2
    done
) &

exec apache2-foreground
