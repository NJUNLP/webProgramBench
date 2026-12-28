# Idempotent startup initialization for Homeland.
#
# Runs after `rails db:migrate` and before Puma starts. It reads the adapter's
# public test values from provided_resource_values.json, then uses Homeland's
# own ActiveRecord models (User, Node, Setting) instead of raw SQL or
# `rails db:seed` (db/seeds.rb uses Node.create!, which is not idempotent).
#
# Rules:
# * never overwrite an existing user's password, state or profile;
# * never overwrite an existing site setting (mailer or otherwise);
# * create only the resources declared in input/initial_rsg.json and
#   input/initial_variables.json.

require "json"
require "securerandom"

INPUT_PATH = ENV.fetch("WCS_INPUT_DIR", "/opt/wcs/input") + "/provided_resource_values.json"
SYSTEM_NODE_NAMES = %w[Fun Movie Music Apple Goolge Coding].freeze

def log(message)
  Rails.logger.info("[wcs-init] #{message}")
end

values = JSON.parse(File.read(INPUT_PATH))
credentials = values.fetch("resources").fetch("AdminAccount")
admin_email = credentials.fetch("ADMIN_ACCOUNT_EMAIL")
admin_password = credentials.fetch("ADMIN_ACCOUNT_PASSWORD")

# 1. SMTP delivery for the unauthenticated Mailu relay.
#
# ApplicationMailer#mail copies Setting.mailer_options into the Mail delivery
# method; the default includes authentication="login", which would raise
# ArgumentError before connecting to a relay that offers no authentication.
# Setting is a native ActiveRecord model backed by RailsSettings, so an explicit
# DB value replaces (not merges) the defaults. Only seed the row when the site
# has no value yet, preserving any administrator-managed configuration.
if Setting.unscoped.where(var: "mailer_options").exists?
  log "mailer_options already configured; leaving it unchanged"
else
  Setting.mailer_options = {
    "address" => "mail.test",
    "port" => 25,
    "domain" => "mail.test",
    "enable_starttls_auto" => false
  }
  Setting.clear_cache
  log "seeded mailer_options for the Mailu SMTP relay"
end

mailer_options = Setting.mailer_options
if mailer_options["authentication"].present? || mailer_options["address"].blank?
  log "WARNING: mailer_options still requires authentication or has no address; mail delivery may fail"
end

# 2. Built-in discussion nodes. db/seeds.rb uses Node.create! while Node.name is
# unique, so a second start would raise; find_or_create_by! is idempotent.
SYSTEM_NODE_NAMES.each do |name|
  Node.find_or_create_by!(name: name) do |node|
    node.summary = "..."
  end
end
log "ensured #{SYSTEM_NODE_NAMES.length} system nodes"

# 3. Startup-seeded administrator.
#
# Homeland has no "first user becomes admin" behavior, and registration is
# public. The account must both carry state=admin (99) and use an email listed
# in Setting.admin_emails (compose sets admin_emails=owner@mail.test). Existing
# accounts are never modified: in particular, a changed password survives a
# container restart.
existing = User.find_by(email: admin_email)
# The seeded account is also identifiable by its login. Keeping this fallback
# prevents a duplicate administrator when the original account's email was
# changed from the settings page between restarts.
existing ||= User.find_by(login: "owner")
if existing
  log "administrator #{admin_email} already exists with state=#{existing.state}; leaving it unchanged"
else
  login = "owner"
  login = "owner-#{SecureRandom.hex(2)}" if User.exists?(login: login)
  user = User.new(
    email: admin_email,
    login: login,
    name: "Owner",
    state: :admin,
    password: admin_password,
    password_confirmation: admin_password
  )
  user.save!
  log "created administrator #{admin_email} with login=#{login} and state=admin"
end

log "initialization complete"
