#!/usr/bin/env ruby
# Validate a staged Homeland export bundle before it replaces /exports.
#
# This runs with plain Ruby (no Rails boot) so the check itself cannot be
# affected by application state. It verifies:
#   * JSON structure of endpoints.json, endpoints.raw.json and schema.json;
#   * endpoints.json equals the shared File.fnmatch filter applied to the raw
#     route inventory, with no duplicate path/method pairs;
#   * every exclusion rule actually matched a raw route and removed a method;
#   * a site-specific set of business endpoints survived filtering;
#   * the PostgreSQL catalog document contains the expected tables, columns and
#     indexes;
#   * the three initial-state files are internally consistent and byte-identical
#     to the adapter's input/ originals.
#
# Exit status is non-zero on the first failed assertion.

require "json"
require_relative "endpoint-tools/filter"

stage, exclusions_path, website_id, input_dir = ARGV
abort "usage: validate-export.rb STAGE EXCLUSIONS WEBSITE_ID INPUT_DIR" unless stage && exclusions_path && website_id && input_dir

def fail!(message)
  warn "[wcs-export] validation error: #{message}"
  exit 1
end

def read_json(path, label)
  JSON.parse(File.read(path))
rescue Errno::ENOENT
  fail!("#{label} is missing (#{path})")
rescue JSON::ParserError => error
  fail!("#{label} is not valid JSON: #{error.message}")
end

def pairs(document)
  document.fetch("endpoints").flat_map do |entry|
    entry.fetch("methods").map { |method| [entry.fetch("path"), method] }
  end
end

def table_map(schema)
  schema.fetch("tables").each_with_object({}) { |table, result| result[table.fetch("name")] = table }
end

# 1. Endpoints.
raw = read_json(File.join(stage, "endpoints.raw.json"), "endpoints.raw.json")
filtered = read_json(File.join(stage, "endpoints.json"), "endpoints.json")
rules = read_json(exclusions_path, "endpoint-exclusions.json")
report = read_json(File.join(stage, "endpoint-filter-report.json"), "endpoint-filter-report.json")

[["endpoints.raw.json", raw], ["endpoints.json", filtered]].each do |label, document|
  fail!("#{label} version is not 1") unless document["version"] == 1
  fail!("#{label} website is #{document['website'].inspect}, expected #{website_id.inspect}") unless document["website"] == website_id
  fail!("#{label} has no endpoints array") unless document["endpoints"].is_a?(Array) && !document["endpoints"].empty?
end

raw_pairs = pairs(raw)
filtered_pairs = pairs(filtered)
fail!("raw route inventory has duplicate path/method pairs") unless raw_pairs.uniq.length == raw_pairs.length
fail!("endpoint list has duplicate path/method pairs") unless filtered_pairs.uniq.length == filtered_pairs.length

expected = WCS::EndpointFilter.apply(JSON.parse(JSON.generate(raw["endpoints"])), rules)
expected_pairs = expected.flat_map { |entry| entry.fetch("methods").map { |method| [entry.fetch("path"), method] } }
missing = expected_pairs - filtered_pairs
extra = filtered_pairs - expected_pairs
fail!("filtered endpoints missing #{missing.first(5).inspect}") unless missing.empty?
fail!("filtered endpoints unexpectedly contain #{extra.first(5).inspect}") unless extra.empty?

filtered.fetch("endpoints").each do |entry|
  fail!("empty path in endpoint entry #{entry.inspect}") if entry["path"].to_s.empty?
  fail!("path #{entry['path']} still contains a format/requirement group") if entry["path"].match?(/\(\.:format\)|\(!/)
  fail!("endpoint #{entry['path']} has no methods") if entry.fetch("methods").empty?
  unexpected = entry.fetch("methods") & %w[HEAD OPTIONS]
  fail!("endpoint #{entry['path']} exposes #{unexpected.join('/')}") unless unexpected.empty?
end

fail!("exclusion report length #{report.length} does not match #{rules.length} rules") unless report.length == rules.length
report.each do |rule|
  if rule.fetch("matched_routes", 0) < 1 || rule.fetch("removed_methods", 0) < 1
    fail!("exclusion rule #{rule['path'].inspect} matched #{rule['matched_routes']} routes and removed #{rule['removed_methods']} methods")
  end
end

required = [
  ["GET", "/"],
  ["GET", "/account/sign_in"],
  ["GET", "/admin"],
  ["GET", "/topics"],
  ["POST", "/topics"],
  ["POST", "/comments"],
  ["POST", "/photos"],
  ["GET", "/likes"],
  ["POST", "/likes"],
  ["DELETE", "/likes/:id"],
  ["DELETE", "/devices/:id"],
  ["GET", "/notifications"],
  ["POST", "/notifications/read"],
  ["DELETE", "/notifications/clean"],
  ["GET", "/topics/no_reply"],
  ["GET", "/topics/popular"],
  ["GET", "/oauth/applications"],
  ["DELETE", "/oauth/applications/:id"],
  ["GET", "/oauth/authorize"],
  ["POST", "/oauth/token"],
  ["GET", "/api/v3/topics"],
  ["POST", "/api/v3/topics"]
]
required.each do |method, path|
  fail!("required endpoint #{method} #{path} is missing") unless filtered_pairs.include?([path, method])
end

# 2. Schema.
schema = read_json(File.join(stage, "schema.json"), "schema.json")
fail!("schema version is not 1") unless schema["version"] == 1
fail!("schema website is #{schema['website'].inspect}") unless schema["website"] == website_id
fail!("schema engine is not postgresql") unless schema.dig("database", "engine") == "postgresql"
tables = table_map(schema)

%w[actions authorizations comments devices nodes notifications oauth_applications
   photos replies search_documents settings team_users topics users].each do |name|
  fail!("schema is missing table #{name}") unless tables.key?(name)
end

user_columns = tables.fetch("users").fetch("columns").map { |column| column.fetch("name") }
%w[login email email_md5 encrypted_password state failed_attempts locked_at].each do |column|
  fail!("users table is missing column #{column}") unless user_columns.include?(column)
end
settings_columns = tables.fetch("settings").fetch("columns").map { |column| column.fetch("name") }
fail!("settings table is missing var/value columns") unless (%w[var value] - settings_columns).empty?

user_email_index = tables.fetch("users").fetch("indexes").find { |index| index["name"] == "index_users_on_email" }
fail!("users.email unique index is missing") unless user_email_index && user_email_index["unique"]
node_names = tables.fetch("nodes").fetch("columns").map { |column| column.fetch("name") }
fail!("nodes table is missing the name column") unless node_names.include?("name")

# 3. Initial state.
initial_rsg = read_json(File.join(stage, "initial_rsg.json"), "initial_rsg.json")
initial_variables = read_json(File.join(stage, "initial_variables.json"), "initial_variables.json")
provided_values = read_json(File.join(stage, "provided_resource_values.json"), "provided_resource_values.json")

%w[initial_rsg.json initial_variables.json provided_resource_values.json].each do |name|
  staged = File.binread(File.join(stage, name))
  original = File.binread(File.join(input_dir, name))
  fail!("#{name} is not byte-identical to #{File.join(input_dir, name)}") unless staged == original
end

nodes = initial_rsg.dig("data", "nodes")
fail!("initial_rsg.json has no AdminAccount node") unless nodes.is_a?(Array) && nodes.any? { |node| node["id"] == "AdminAccount" }
admin_node = nodes.find { |node| node["id"] == "AdminAccount" }
fail!("AdminAccount is not active") unless admin_node["status"] == "ACTIVE"
fail!("AdminAccount permission is not administrator") unless admin_node.dig("attributes", "permission", "value") == "administrator"

variables = initial_variables.fetch("variables")
bindings = initial_variables.fetch("bindings")
fail!("expected exactly two initial variables") unless variables.length == 2
variables.each do |variable|
  fail!("variable #{variable['name']} is not bound to AdminAccount") unless variable["resource"] == "AdminAccount"
  regexp = Regexp.new(variable.fetch("regex"))
  fail!("example for #{variable['name']} does not match its regex") unless regexp.match?(variable.fetch("example"))
  binding = bindings.find { |candidate| candidate["resource"] == variable["resource"] && candidate["variable"] == variable["name"] }
  fail!("missing supplied binding for #{variable['name']}") unless binding
  fail!("binding for #{variable['name']} is not efg_node=null") unless binding["efg_node"].nil?
  fail!("binding for #{variable['name']} is not supplied/human_provided") unless binding["binding_type"] == "supplied" && binding["source"] == "human_provided"
end
fail!("initial_variables analyzed_efg_nodes is not empty") unless initial_variables.fetch("analyzed_efg_nodes") == []

values = provided_values.fetch("resources")
fail!("provided values do not declare AdminAccount") unless values.key?("AdminAccount")
variables.each do |variable|
  value = values.fetch("AdminAccount")[variable.fetch("name")]
  fail!("provided values are missing #{variable['name']}") if value.nil?
  fail!("provided value for #{variable['name']} does not match its regex") unless Regexp.new(variable.fetch("regex")).match?(value)
  fail!("provided value for #{variable['name']} does not equal its example") unless value == variable.fetch("example")
end

warn "[wcs-export] validated #{filtered_pairs.length} endpoint methods across #{filtered.fetch('endpoints').length} paths, #{tables.length} tables and #{variables.length} initial variables"
