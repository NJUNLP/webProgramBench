# Accounts

The website starts with one active administrator account. Both server and
account onboarding are complete.

- Sign-in email: `owner@mail.test`
- Password: `Example-website-123!`

The reconstructed website must create this account and apply the initial
settings idempotently at startup through its startup script or an initialization
routine it invokes. These credentials must work on a fresh deployment.
Initialization must preserve subsequent changes to the account and settings,
including password changes.
