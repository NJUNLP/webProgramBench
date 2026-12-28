# Accounts

The following administrator account is created when the website first starts:

- Email / sign-in: `owner@mail.test`
- Password: `example-website-password`

The reconstructed website must create this account idempotently at startup
through its startup script or an initialization routine it invokes. The same
credentials must work on a fresh deployment. Initialization must preserve
subsequent changes to the account, including password changes.
