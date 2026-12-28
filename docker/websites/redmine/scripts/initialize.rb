# frozen_string_literal: true

# Idempotent Redmine initial state.
#
# Redmine is not a zero-seed application: migration 001_setup unconditionally
# creates an administrator (login "admin", email "admin@dummy.invalid"), and
# migration 20160404080304 sets must_change_passwd for an administrator that
# has never signed in. This script converts that untouched installer account
# into the public experiment administrator declared by the adapter input, and
# seeds the first-boot settings that Redmine keeps in the database.
#
# The conversion happens only while the installer account is still untouched.
# A later start therefore never overwrites a changed login, email, password or
# any setting that the user has modified.

require 'json'

VALUES_PATH = ENV.fetch('WCS_PROVIDED_VALUES', '/opt/wcs/input/provided_resource_values.json')
RESOURCE = 'InitialAdministratorAccount'
INSTALLER_LOGIN = 'admin'
INSTALLER_EMAIL = 'admin@dummy.invalid'

def log(message)
  warn "[wcs-init] #{message}"
end

def load_credentials
  values = JSON.parse(File.read(VALUES_PATH))
  values.fetch('resources').fetch(RESOURCE)
end

# Settings that make the native mail, registration and UI boundaries match the
# deployed experiment: absolute links point at the public site name, mail is
# sent from the experiment domain, public registration stays in "e-mail
# confirmation by an administrator" mode, and every optional integration that
# the adapter excludes stays disabled through its own native switch.
def seed_first_boot_settings
  settings = {
    'host_name' => ENV.fetch('WCS_SITE_HOST', 'website.test'),
    'protocol' => 'http',
    'mail_from' => ENV.fetch('SMTP_FROM', 'noreply@mail.test'),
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
  settings.each { |name, value| Setting[name] = value }
  log "seeded first-boot settings (#{settings.keys.join(', ')})"
end

credentials = load_credentials
login = credentials.fetch('INITIAL_ADMIN_LOGIN')
email = credentials.fetch('INITIAL_ADMIN_EMAIL')
password = credentials.fetch('INITIAL_ADMIN_PASSWORD')

if User.exists?(login: login)
  # The public administrator already exists: this is a later start (or a
  # restored database), so keep every account and setting exactly as it is.
  log "administrator #{login} already exists; leaving accounts and settings unchanged"
  exit 0
end

installer_admin = User.find_by_login(INSTALLER_LOGIN)
if installer_admin.nil? || installer_admin.mail != INSTALLER_EMAIL
  # Nothing was silently changed: report the unexpected state instead of
  # inventing an administrator.
  log "no untouched installer administrator found; expected login #{INSTALLER_LOGIN.inspect} with email #{INSTALLER_EMAIL.inspect}"
  exit 0
end

# Seed settings first so a failure aborts while the installer account is still
# recognizable on the next start; the conversion below is the commit point.
seed_first_boot_settings

installer_admin.login = login
installer_admin.mail = email
installer_admin.password = password
installer_admin.password_confirmation = password
installer_admin.status = User::STATUS_ACTIVE
installer_admin.admin = true
installer_admin.must_change_passwd = false
installer_admin.save!

log "converted the installer administrator to #{login} (#{email}) and cleared must_change_passwd"
