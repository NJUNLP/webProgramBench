# Framework-independent filtering of an export's normalized path/method fields.
# Patterns use Ruby's standard File.fnmatch; omitted methods means all methods.
module WCS
  module EndpointFilter
    def self.apply(entries, rules)
      entries.each_with_object([]) do |entry, result|
        methods = entry.fetch('methods').dup
        rules.each do |rule|
          next unless File.fnmatch(rule.fetch('path'), entry.fetch('path'))
          methods -= rule.fetch('methods', methods).map(&:upcase)
        end
        result << entry.merge('methods' => methods) unless methods.empty?
      end
    end
  end
end
