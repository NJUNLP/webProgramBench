require 'json'
require 'time'
require_relative 'filter'

module WCS
  module ExportEndpoints
    def self.call(website, exclusions)
      # Use the same native Journey registry as `rails routes`; preserve its
      # metadata. Adapter rules only select exported path/method combinations.
      entries = Rails.application.routes.routes.map do |route|
        verbs = if route.verb.nil? || route.verb.to_s.empty?
                  %w[GET POST PUT PATCH DELETE HEAD OPTIONS]
                else
                  route.verb.to_s.scan(/[A-Z]+/).uniq.sort
                end
        path_spec = route.path.spec.to_s
        {
          'methods' => verbs, 'path' => path_spec.sub(/\(\.:format\)\z/, ''),
          'name' => route.name, 'verb' => route.verb.to_s, 'path_spec' => path_spec,
          'defaults' => route.defaults,
          'requirements' => route.requirements.each_with_object({}) { |(k, v), h| h[k.to_s] = v.to_s }
        }
      end.reject { |entry| entry['path'].empty? }
      rules = JSON.parse(File.read(exclusions))
      entries = EndpointFilter.apply(entries, rules)
      entries.sort_by! { |entry| [entry['path'], entry['methods'].join(','), entry['name'].to_s] }
      puts JSON.pretty_generate('version' => 1, 'created' => Time.now.utc.iso8601,
                                'website' => website, 'endpoints' => entries)
    end
  end
end
