#!/bin/sh
set -eu
export PGOPTIONS="${PGOPTIONS:+$PGOPTIONS }-c default_transaction_read_only=on"
exec psql -XAtq --set=ON_ERROR_STOP=1 --set=website_id="$WCS_WEBSITE_ID" -f /opt/wcs/tools/schema.sql
