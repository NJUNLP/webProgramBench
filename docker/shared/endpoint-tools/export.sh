#!/bin/sh
# Collect a website adapter's complete AutoTestSuite input bundle.
set -eu
mkdir -p /exports
bundle exec rails runner /opt/wcs/export-endpoints.rb > /exports/endpoints.json
sh /opt/wcs/export-schema > /exports/schema.json
cp /opt/wcs/input/*.json /exports/
