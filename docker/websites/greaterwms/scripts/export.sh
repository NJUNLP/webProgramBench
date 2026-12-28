#!/bin/sh
# Build a complete AutoTestSuite input bundle inside the running target.
#
# Every artifact is written into a fresh directory on the same filesystem as the
# delivery pointer. Only after the whole bundle validates is the pointer swapped
# with an atomic rename; a failed generation leaves the previous valid batch
# untouched, so consumers never observe a mixed "new routes + old schema" pack.
#
# Delivery shape:
#   /exports -> /var/lib/wcs-exports/current -> /var/lib/wcs-exports/batch.XXXXXX
#
# Failure injection for acceptance:
#   WCS_EXPORT_FAIL_AFTER_ROUTES=1    after routes, before schema
#   WCS_EXPORT_FAIL_BEFORE_PUBLISH=1  after validation, before pointer swap
#   WCS_EXPORT_FAIL_AFTER_PUBLISH=1   after the pointer swap, before disarming traps
set -eu

APP_ROOT="${WCS_APP_ROOT:-/GreaterWMS}"
WCS_HOME="${WCS_HOME:-/opt/wcs}"
WCS_WEBSITE_ID="${WCS_WEBSITE_ID:-greaterwms}"
export WCS_APP_ROOT="$APP_ROOT"
export WCS_WEBSITE_ID

EXPORT_ROOT="${WCS_EXPORT_ROOT:-/var/lib/wcs-exports}"
EXPORTS_LINK="${WCS_EXPORTS_LINK:-/exports}"
STAGE_PARENT="$EXPORT_ROOT"

if [ -e "$EXPORTS_LINK" ] && [ ! -L "$EXPORTS_LINK" ]; then
  echo "export: refusing to use $EXPORTS_LINK: it exists but is not a managed symlink" >&2
  exit 1
fi

mkdir -p "$STAGE_PARENT"
stage=$(mktemp -d "$STAGE_PARENT/batch.XXXXXX")

# Cleanup must never remove a batch that has already been committed. A signal
# or an error between the atomic rename and the trap reset would otherwise
# delete the directory that /var/lib/wcs-exports/current now points at, leaving
# a dangling delivery pointer. Compare the resolved current target with this
# staging directory and keep the batch once it is published.
cleanup() {
  status=$?
  if [ -L "$EXPORT_ROOT/current" ] \
    && [ "$(readlink -f "$EXPORT_ROOT/current" 2>/dev/null || true)" = "$(readlink -f "$stage" 2>/dev/null || true)" ]; then
    exit "$status"
  fi
  rm -rf "$stage"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

echo "export: staging batch in $stage" >&2

python "$WCS_HOME/export-native.py" "$stage"

# Django/DRF registry reconciliation. Import-time chatter goes to stderr.
python "$WCS_HOME/export-endpoints.py" > "$stage/endpoints.registry.json"

# Merge the native OpenAPI document with the independently enumerated runtime
# routes; every native operation must match exactly one registry route.
python3 "$WCS_HOME/tools/native-openapi.py" "$stage" "$WCS_WEBSITE_ID"

# Adapter exclusions only filter path/method pairs; native metadata is kept.
python3 "$WCS_HOME/tools/filter.py" "$WCS_HOME/endpoint-exclusions.json" \
  < "$stage/endpoints.raw.json" > "$stage/endpoints.json"

if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = 1 ]; then
  echo "export: injected failure after routes (WCS_EXPORT_FAIL_AFTER_ROUTES=1)" >&2
  exit 23
fi

sh "$WCS_HOME/tools/schema.sh" > "$stage/schema.json"

# The three initial inputs are copied byte for byte; zero-byte files stay zero
# byte and are never JSON-parsed or rewritten as {}.
cp "$WCS_HOME"/input/*.json "$stage/"

WCS_INPUT_DIR="$WCS_HOME/input" \
  WCS_EXCLUSIONS="$WCS_HOME/endpoint-exclusions.json" \
  python3 "$WCS_HOME/validate-export.py" "$stage"

if [ "${WCS_EXPORT_FAIL_BEFORE_PUBLISH:-0}" = 1 ]; then
  echo "export: injected failure after validation (WCS_EXPORT_FAIL_BEFORE_PUBLISH=1)" >&2
  exit 24
fi

# Atomic publish: both paths are on the same filesystem, so rename(2) replaces
# the current pointer without exposing a partial directory.
ln -sfn "$stage" "$EXPORT_ROOT/next"
mv -Tf "$EXPORT_ROOT/next" "$EXPORT_ROOT/current"

if [ ! -L "$EXPORTS_LINK" ]; then
  ln -s "$EXPORT_ROOT/current" "$EXPORTS_LINK"
fi

# Failure injection at the post-publication boundary: the pointer already
# names the new batch, so this exercises the cleanup rule that must not delete
# a committed batch when the process stops before it disarms the traps.
if [ "${WCS_EXPORT_FAIL_AFTER_PUBLISH:-0}" = 1 ]; then
  echo "export: injected failure after publish (WCS_EXPORT_FAIL_AFTER_PUBLISH=1)" >&2
  exit 25
fi

trap - EXIT HUP INT TERM
echo "export: published batch $stage" >&2
