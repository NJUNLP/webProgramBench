#!/bin/sh
# Complete TypeScript check of the API image build.
#
# Runs `tsc --noEmit` in strict mode over the upstream API program *and* the WCS
# adapter entry points in wcs/ (see tsconfig.wcs.json). The check is complete:
# every file in the program is type checked. Because upstream 1.56.0 does not
# compile cleanly under its own lockfile, the known upstream errors are listed
# in api-typecheck-baseline.txt and the build fails when the reported set
# differs from that list:
#
#   - any error not in the baseline  -> fail (including line-number shifts)
#   - any error in wcs/**            -> fail, always (adapter code must be clean)
#   - a baseline entry that is gone  -> reported, not fatal (upstream fixed it)
#
# Usage (inside the api build stage, from api/): sh ./wcs/typecheck-api.sh
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
baseline=$here/api-typecheck-baseline.txt
output=$(mktemp)
status=0
pnpm exec tsc --noEmit -p ./tsconfig.wcs.json >"$output" 2>&1 || status=$?

# Normalize "src/a.ts(1,2): error TS1234: text" to "src/a.ts(1,2): error TS1234".
sed -n 's/^\([^(][^()]*([0-9][0-9]*,[0-9][0-9]*)\): error \(TS[0-9][0-9]*\).*/\1: error \2/p' \
    "$output" | sort -u >"$output.errors"

if [ ! -s "$output.errors" ]; then
    echo "type check: passed with no errors"
    rm -f "$output" "$output.errors"
    [ "$status" -eq 0 ] || { echo "type check: tsc failed without a parseable error" >&2; exit "$status"; }
    exit 0
fi

awk 'NF && $1 !~ /^#/' "$baseline" | sort -u >"$output.baseline"

echo "type check: $(wc -l <"$output.errors") error(s) reported"
comm -23 "$output.errors" "$output.baseline" >"$output.new"
comm -13 "$output.errors" "$output.baseline" >"$output.gone"

adapter_errors=$(grep -c '^wcs/' "$output.errors" || true)

if [ -s "$output.new" ] || [ "$adapter_errors" -ne 0 ]; then
    echo "" >&2
    echo "type check FAILED" >&2
    if [ -s "$output.new" ]; then
        echo "errors outside the upstream baseline:" >&2
        sed 's/^/  /' "$output.new" >&2
    fi
    if [ "$adapter_errors" -ne 0 ]; then
        echo "errors in WCS adapter code (wcs/):" >&2
        grep '^wcs/' "$output.errors" | sed 's/^/  /' >&2
    fi
    echo "" >&2
    echo "full tsc output:" >&2
    sed 's/^/  /' "$output" >&2
    rm -f "$output" "$output.errors" "$output.baseline" "$output.new" "$output.gone"
    exit 1
fi

if [ -s "$output.gone" ]; then
    echo "note: baseline entries no longer reported (upstream fixed them):"
    sed 's/^/  /' "$output.gone"
fi

echo "type check: passed (only the $(wc -l <"$output.baseline") known upstream error(s), none in wcs/)"
rm -f "$output" "$output.errors" "$output.baseline" "$output.new" "$output.gone"
exit 0
