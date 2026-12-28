# frozen_string_literal: true

# Export the native Rails/Journey route inventory for Redmine.
#
# The framework registry is the same source used by `bin/rails routes` and by
# the shared docker/shared/endpoint-tools/export.rb. This adapter writes the
# unfiltered inventory first (audit), then applies the adapter exclusions with
# the shared framework-independent filter, and finally records which rules
# actually matched. The per-rule report lets acceptance fail a rule that no
# longer corresponds to a real native route instead of silently excluding
# nothing.
#
# Usage:
#   ruby export-endpoints.rb WEBSITE EXCLUSIONS RAW_JSON FILTERED_JSON REPORT_JSON

require 'json'
require 'time'
require_relative 'endpoint-tools/filter'

website, exclusions_path, raw_path, filtered_path, report_path = ARGV
website = ENV.fetch('WCS_WEBSITE_ID', 'redmine') if website.nil? || website.empty?
if [exclusions_path, raw_path, filtered_path].any? { |value| value.nil? || value.empty? }
  abort 'usage: export-endpoints.rb WEBSITE EXCLUSIONS RAW_JSON FILTERED_JSON REPORT_JSON'
end

# Journey stores the accepted verbs as a string such as "GET" or "GET|POST".
# Entries without a verb (engine mounts, legacy declarations) accept every
# method, matching the shared exporter.
def route_methods(route)
  verb = route.verb.to_s
  return %w[GET POST PUT PATCH DELETE HEAD OPTIONS] if verb.empty?

  verb.scan(/[A-Z]+/).uniq.sort
end

def json_safe(value)
  case value
  when String, Numeric, TrueClass, FalseClass, NilClass
    value
  else
    value.to_s
  end
end

entries = Rails.application.routes.routes.map do |route|
  path_spec = route.path.spec.to_s
  {
    'methods' => route_methods(route),
    'path' => path_spec.sub(/\(\.:format\)\z/, ''),
    'name' => route.name,
    'verb' => route.verb.to_s,
    'path_spec' => path_spec,
    'defaults' => route.defaults.each_with_object({}) { |(key, value), hash| hash[key.to_s] = json_safe(value) },
    'requirements' => route.requirements.each_with_object({}) { |(key, value), hash| hash[key.to_s] = value.to_s }
  }
end.reject { |entry| entry['path'].empty? }

sort_key = ->(entry) { [entry['path'], entry['methods'].join(','), entry['name'].to_s] }
entries.sort_by!(&sort_key)

raw_document = {
  'version' => 1,
  'created' => Time.now.utc.iso8601,
  'website' => website,
  'endpoints' => entries
}
File.write(raw_path, "#{JSON.pretty_generate(raw_document)}\n")

rules = JSON.parse(File.read(exclusions_path))
raise 'endpoint-exclusions.json must contain an array' unless rules.is_a?(Array)

kept = WCS::EndpointFilter.apply(entries, rules)
kept.sort_by!(&sort_key)
filtered_document = raw_document.merge('endpoints' => kept)
File.write(filtered_path, "#{JSON.pretty_generate(filtered_document)}\n")

if report_path && !report_path.empty?
  report = rules.each_with_index.map do |rule, index|
    pattern = rule.fetch('path')
    matched = entries.select { |entry| File.fnmatch(pattern, entry.fetch('path')) }
    removed = matched.sum do |entry|
      methods = entry.fetch('methods')
      remaining = methods - rule.fetch('methods', methods).map(&:upcase)
      methods.size - remaining.size
    end
    {
      'index' => index,
      'path' => pattern,
      'methods' => rule['methods'],
      'matched_endpoints' => matched.size,
      'removed_methods' => removed,
      'reason' => rule['reason']
    }
  end
  File.write(
    report_path,
    "#{JSON.pretty_generate('version' => 1, 'website' => website, 'raw_endpoints' => entries.size,
                            'kept_endpoints' => kept.size, 'rules' => report)}\n"
  )
end

warn "[wcs-export] native routes=#{entries.size} kept=#{kept.size} rules=#{rules.size}"
