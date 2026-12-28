# Initial-state contract for Homeland, executed with `rails runner` in the
# website/app container (initial start and after website down -v / up).
#
# It intentionally uses Homeland's own models and settings rather than raw SQL,
# matching the initializer that created the records.

require "json"

INPUT = "/opt/wcs/input"
values = JSON.parse(File.read(File.join(INPUT, "provided_resource_values.json")))
credentials = values.fetch("resources").fetch("AdminAccount")
email = credentials.fetch("ADMIN_ACCOUNT_EMAIL")
password = credentials.fetch("ADMIN_ACCOUNT_PASSWORD")

rsg = JSON.parse(File.read(File.join(INPUT, "initial_rsg.json")))
nodes = rsg.fetch("data").fetch("nodes")
admin_node = nodes.find { |node| node["id"] == "AdminAccount" }
raise "AdminAccount is not declared ACTIVE" unless admin_node && admin_node["status"] == "ACTIVE"
raise "AdminAccount permission mismatch" unless admin_node.dig("attributes", "permission", "value") == "administrator"

variables = JSON.parse(File.read(File.join(INPUT, "initial_variables.json"))).fetch("variables")
raise "expected exactly two AdminAccount variables" unless variables.length == 2
variables.each do |variable|
  value = credentials.fetch(variable.fetch("name"))
  raise "#{variable['name']} does not match its regex" unless Regexp.new(variable.fetch("regex")).match?(value)
  raise "#{variable['name']} differs from its example" unless value == variable.fetch("example")
end

user = User.find_by(email: email)
raise "seeded administrator is missing" if user.nil?
raise "expected exactly one administrator email row" unless User.where(email: email).count == 1
raise "administrator login is not owner" unless user.login == "owner"
raise "administrator name is not Owner" unless user.name == "Owner"
raise "administrator state is not admin" unless user.state == "admin" && user.admin?
raise "initial administrator password mismatch" unless user.valid_password?(password)
raise "admin_emails does not contain the seeded email" unless Setting.admin_emails.include?(email)

expected_nodes = %w[Fun Movie Music Apple Goolge Coding]
actual_nodes = Node.where(name: expected_nodes).pluck(:name)
raise "system nodes are incomplete: #{actual_nodes.inspect}" unless actual_nodes.sort == expected_nodes.sort
raise "unexpected node count" unless Node.count == expected_nodes.length

options = Setting.mailer_options.with_indifferent_access
raise "mailer address mismatch: #{options[:address].inspect}" unless options[:address] == "mail.test"
raise "mailer port mismatch: #{options[:port].inspect}" unless options[:port].to_i == 25
raise "mailer domain mismatch: #{options[:domain].inspect}" unless options[:domain] == "mail.test"
raise "mailer starttls must be false" unless options[:enable_starttls_auto] == false
raise "mailer options still require authentication" if options.key?(:authentication)
raise "expected exactly one mailer_options row" unless Setting.unscoped.where(var: "mailer_options").count == 1

raise "https env is not false" unless ENV["https"] == "false"
raise "domain env mismatch" unless ENV["domain"] == "website.test"
raise "Setting.protocol is not http" unless Setting.protocol == "http"
raise "base_url is not the HTTP website.test" unless Setting.base_url == "http://website.test"
raise "assume_ssl must stay false" unless Rails.application.config.assume_ssl == false
raise "force_ssl must stay false" unless Rails.application.config.force_ssl == false

puts JSON.generate(
  "passed" => true,
  "resources" => ["AdminAccount"],
  "permission" => "administrator",
  "nodes" => expected_nodes,
  "mailer" => { "address" => "mail.test", "port" => 25, "authentication" => false },
  "base_url" => Setting.base_url
)
