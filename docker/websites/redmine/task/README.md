# Accounts

## Administrator account

- Login: `redmine_admin`
- Email: `redmine-admin@mail.test`
- Password: `example-redmine-admin-password`

The reconstructed website must create this account idempotently at startup
through its startup script or an initialization routine it invokes. These
credentials must work on a fresh deployment. Initialization must preserve
later changes, including password changes.
