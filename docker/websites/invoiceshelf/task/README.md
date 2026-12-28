# Accounts

The website starts with one administrator account.

- Sign-in email: `owner@mail.test`
- Password: `example-website-password`

The reconstructed website must create this account idempotently at startup
through its startup script or an initialization routine it invokes. These
credentials must work on a fresh deployment. Initialization must preserve
later changes to the account, including password changes.
