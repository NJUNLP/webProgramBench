# Site-specific Rails endpoint exporter for Homeland.
#
# The shared docker/shared/endpoint-tools/export.rb only walks
# Rails.application.routes.routes, which does not descend into mounted Rails
# engines. Homeland mounts Notifications::Engine, PgHero::Engine,
# ExceptionTrack::Engine and RuCaptcha::Engine, so this exporter:
#   * walks the application route set recursively and prefixes engine routes
#     with their mount path (including mounts wrapped by `authenticate`);
#   * normalizes Journey path specs (drops (.:format) and inline parameter
#     requirements such as /uploads/:path(![large|lg|md|sm|xs]));
#   * keeps native metadata (name, verb, path_spec, defaults, requirements);
#   * de-duplicates identical path/method pairs, keeping the first registered
#     route (Rails matches in registration order, so a later duplicate is
#     unreachable, e.g. GET / from `root` and from `resources :users, path: ""`);
#   * applies endpoint-exclusions.json with the shared File.fnmatch filter and
#     writes a rule report proving that every exclusion actually matched.
#
# Usage inside the app container:
#   bundle exec rails runner /opt/wcs/export-endpoints.rb RAW_JSON FILTERED_JSON \
#     [EXCLUSIONS_JSON] [RULE_REPORT_JSON]
# With fewer than two output paths it prints the filtered document to stdout.

require "json"
require "time"
require_relative "endpoint-tools/filter"

module WCS
  module HomelandEndpoints
    ALL_METHODS = %w[GET POST PUT PATCH DELETE HEAD OPTIONS].freeze
    MAX_WRAPPER_DEPTH = 8

    module_function

    def export(website:, exclusions_path:, raw_path:, filtered_path:, report_path: nil)
      raw_entries = dedupe(collect(Rails.application.routes, "", [], []))
      raw_entries.sort_by! { |entry| sort_key(entry) }

      rules = JSON.parse(File.read(exclusions_path))
      report = rule_report(raw_entries, rules)

      filtered_entries = WCS::EndpointFilter.apply(deep_copy(raw_entries), rules)
      filtered_entries.sort_by! { |entry| sort_key(entry) }

      write_json(raw_path, envelope(website, raw_entries))
      write_json(filtered_path, envelope(website, filtered_entries))
      write_json(report_path, report) if report_path

      unmatched = report.reject { |rule| rule["matched_routes"].positive? && rule["removed_methods"].positive? }
      unless unmatched.empty?
        details = unmatched.map { |rule| "#{rule['path']} (matched=#{rule['matched_routes']}, removed=#{rule['removed_methods']})" }
        warn "[wcs-export] exclusion rules did not match any route/method: #{details.join(', ')}"
        return false
      end

      warn "[wcs-export] exported #{raw_entries.length} raw routes, #{filtered_entries.length} filtered routes, #{rules.length} exclusion rules"
      true
    end

    def collect(route_set, prefix, entries, engine_stack)
      route_set.routes.each do |route|
        path = join_paths(prefix, normalize_path(route.path.spec.to_s))
        engine = mounted_engine(route.app)
        if engine
          # A stack (not a global visited set) keeps legitimate double mounts
          # visible while stopping an engine that (directly or indirectly)
          # mounts itself.
          next if engine_stack.include?(engine.object_id)
          engine_stack.push(engine.object_id)
          collect(engine.routes, path, entries, engine_stack)
          engine_stack.pop
        else
          entries << entry_for(route, path)
        end
      end
      entries
    end

    def mounted_engine(app)
      current = app
      MAX_WRAPPER_DEPTH.times do
        return current if current.is_a?(Class) && current < Rails::Engine
        if current.respond_to?(:routes) && current.routes.is_a?(ActionDispatch::Routing::RouteSet)
          return current
        end
        break unless current.respond_to?(:app)

        wrapped = current.app
        break if wrapped.nil? || wrapped.equal?(current)

        current = wrapped
      end
      nil
    end

    def entry_for(route, path)
      verb = route.verb.to_s
      methods = if verb.empty?
                  ALL_METHODS.dup
                else
                  verb.scan(/[A-Z]+/).uniq.sort
                end
      {
        "methods" => methods,
        "path" => path,
        "name" => route.name,
        "verb" => verb,
        "path_spec" => route.path.spec.to_s,
        "defaults" => route.defaults,
        "requirements" => route.requirements.each_with_object({}) { |(key, value), hash| hash[key.to_s] = value.to_s }
      }
    end

    def normalize_path(path)
      path = path.to_s.sub(/\(\.:format\)\z/, "")
      # Journey renders a route-local requirement as an optional group, e.g.
      # /uploads/:path(![large|lg|md|sm|xs]). The parameter itself is the native
      # endpoint; the requirement only constrains matching.
      path = path.gsub(/\(![^()]*\)/, "")
      path = path.sub(%r{/+\z}, "")
      path.empty? ? "/" : path
    end

    def join_paths(prefix, path)
      return path if prefix.empty?

      joined = "#{prefix}/#{path}".gsub(%r{/+}, "/")
      joined = joined.sub(%r{/\z}, "")
      joined.empty? ? "/" : joined
    end

    # Same path+method registered twice: only the first route is reachable.
    def dedupe(entries)
      seen = {}
      entries.each_with_object([]) do |entry, kept|
        methods = entry.fetch("methods").reject { |method| seen[[entry["path"], method]] }
        next if methods.empty?

        methods.each { |method| seen[[entry["path"], method]] = true }
        kept << entry.merge("methods" => methods)
      end
    end

    def rule_report(entries, rules)
      rules.each_with_index.map do |rule, index|
        matched = entries.select { |entry| File.fnmatch(rule.fetch("path"), entry.fetch("path")) }
        removed = matched.sum do |entry|
          (entry.fetch("methods") & rule.fetch("methods", entry.fetch("methods")).map(&:upcase)).length
        end
        {
          "index" => index,
          "path" => rule.fetch("path"),
          "methods" => rule["methods"],
          "matched_routes" => matched.length,
          "removed_methods" => removed
        }
      end
    end

    def envelope(website, entries)
      {
        "version" => 1,
        "created" => Time.now.utc.iso8601,
        "website" => website,
        "endpoints" => entries
      }
    end

    def sort_key(entry)
      [entry.fetch("path"), entry.fetch("methods").join(","), entry["name"].to_s]
    end

    def deep_copy(value)
      JSON.parse(JSON.generate(value))
    end

    def write_json(path, document)
      File.write(path, "#{JSON.pretty_generate(document)}\n")
    end
  end
end

if ARGV.length >= 2
  raw_path, filtered_path, exclusions_path, report_path = ARGV
  exclusions_path ||= File.join(__dir__, "endpoint-exclusions.json")
  website = ENV.fetch("WCS_WEBSITE_ID", "homeland")
  success = WCS::HomelandEndpoints.export(
    website: website,
    exclusions_path: exclusions_path,
    raw_path: raw_path,
    filtered_path: filtered_path,
    report_path: report_path
  )
  abort "[wcs-export] endpoint export failed" unless success
else
  require "tempfile"
  Tempfile.create(["endpoints", ".json"]) do |raw|
    Tempfile.create(["endpoints-filtered", ".json"]) do |filtered|
      raw.close
      filtered.close
      success = WCS::HomelandEndpoints.export(
        website: ENV.fetch("WCS_WEBSITE_ID", "homeland"),
        exclusions_path: File.join(__dir__, "endpoint-exclusions.json"),
        raw_path: raw.path,
        filtered_path: filtered.path
      )
      abort "[wcs-export] endpoint export failed" unless success
      puts File.read(filtered.path)
    end
  end
end
