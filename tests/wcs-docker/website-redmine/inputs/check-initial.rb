# frozen_string_literal: true

# Native initial-state contract, executed inside the running target with
#   bundle exec rails runner <this file>
# It uses Redmine's own models and settings, not raw SQL, so the check follows
# the same semantics as the application and the initializer.

require 'json'

values_path = ENV.fetch('WCS_PROVIDED_VALUES', '/opt/wcs/input/provided_resource_values.json')
values = JSON.parse(File.read(values_path)).fetch('resources').fetch('InitialAdministratorAccount')
login = values.fetch('INITIAL_ADMIN_LOGIN')
email = values.fetch('INITIAL_ADMIN_EMAIL')
password = values.fetch('INITIAL_ADMIN_PASSWORD')

def fail!(message)
  warn "[wcs-check] FAIL: #{message}"
  exit 1
end

adapter = ActiveRecord::Base.connection.adapter_name
fail!("database adapter is #{adapter}, expected PostgreSQL") unless adapter == 'PostgreSQL'
version = ActiveRecord::Base.connection.select_value('SHOW server_version')
fail!("unexpected PostgreSQL version #{version}") unless version.to_s.start_with?('17.')

admin = User.find_by_login(login)
fail!("administrator #{login.inspect} is missing") unless admin
fail!("#{login.inspect} is not an administrator") unless admin.admin?
fail!("#{login.inspect} is not active") unless admin.status == User::STATUS_ACTIVE
fail!("#{login.inspect} still must change its password") if admin.must_change_passwd?
fail!("#{login.inspect} has mail #{admin.mail.inspect}") unless admin.mail == email
fail!("#{login.inspect} does not accept the provided password") unless admin.check_password?(password)
fail!('there must be exactly one administrator') unless User.where(admin: true).count == 1

expected_settings = {
  'host_name' => 'website.test',
  'protocol' => 'http',
  'mail_from' => 'noreply@mail.test',
  'self_registration' => '2',
  'login_required' => '0',
  'lost_password' => '1',
  'twofa' => '0',
  'rest_api_enabled' => '0',
  'webhooks_enabled' => '0',
  'sys_api_enabled' => '0',
  'mail_handler_api_enabled' => '0',
  'gravatar_enabled' => '0',
  'jsonp_enabled' => '0',
  'default_language' => 'en'
}
expected_settings.each do |name, expected|
  actual = Setting[name].to_s
  fail!("Setting[#{name}] is #{actual.inspect}, expected #{expected.inspect}") unless actual == expected
end
fail!('Setting.rest_api_enabled? must stay false') if Setting.rest_api_enabled?
fail!('Webhook.enabled? must stay false') if Webhook.enabled?

roles = Role.where(builtin: 0).order(:position).pluck(:name)
fail!("assignable roles are #{roles.inspect}") unless roles == %w[Manager Developer Reporter]
fail!("builtin roles are #{Role.where.not(builtin: 0).order(:builtin).pluck(:name).inspect}") unless Role.where.not(builtin: 0).order(:builtin).pluck(:name) == ['Non member', 'Anonymous']
fail!("trackers are #{Tracker.order(:position).pluck(:name).inspect}") unless Tracker.order(:position).pluck(:name) == %w[Bug Feature Support]
fail!("issue statuses are #{IssueStatus.order(:position).pluck(:name).inspect}") unless IssueStatus.order(:position).pluck(:name) == ['New', 'In Progress', 'Resolved', 'Feedback', 'Closed', 'Rejected']
fail!('issue priorities are incomplete') unless IssuePriority.order(:position).pluck(:name) == ['Low', 'Normal', 'High', 'Urgent', 'Immediate']
fail!('document categories are incomplete') unless DocumentCategory.order(:position).pluck(:name) == ['User documentation', 'Technical documentation']
fail!('time entry activities are incomplete') unless TimeEntryActivity.order(:position).pluck(:name) == %w[Design Development]
fail!('default project modules were not loaded') unless Setting.default_projects_modules.sort == %w[boards calendar documents files gantt issue_tracking news repository time_tracking wiki]

fail!("expected no projects, found #{Project.count}") unless Project.count.zero?
fail!("expected no issues, found #{Issue.count}") unless Issue.count.zero?
fail!("expected no members, found #{Member.count}") unless Member.count.zero?
fail!("expected no attachments, found #{Attachment.count}") unless Attachment.count.zero?
fail!("expected no OAuth applications, found #{Doorkeeper::Application.count}") unless Doorkeeper::Application.count.zero?
fail!("expected no webhooks, found #{Webhook.count}") unless Webhook.count.zero?
fail!("expected no auth sources, found #{AuthSource.count}") unless AuthSource.count.zero?

fail!('Pandoc markdownizer is not available') unless Redmine::Markdownizer.available?
fail!('DOCX preview is not supported by the installed Pandoc') unless Redmine::Markdownizer.supports?('sample.docx')
fail!('XLSX preview must not be advertised with Pandoc 3.1') if Redmine::Markdownizer.supports?('sample.xlsx')
fail!('PPTX preview must not be advertised with Pandoc 3.1') if Redmine::Markdownizer.supports?('sample.pptx')

puts JSON.generate(
  'ok' => true,
  'administrator' => login,
  'email' => email,
  'database' => adapter,
  'server_version' => version,
  'roles' => roles,
  'trackers' => Tracker.count,
  'statuses' => IssueStatus.count,
  'priorities' => IssuePriority.count,
  'projects' => Project.count,
  'settings' => expected_settings
)
