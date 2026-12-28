# Accounts

The following administrator account and empty workspace are created when the
website first starts:

- Sign-in email: `owner@mail.test`
- Password: `Example-website-123!`
- Workspace name: `WCS Workspace`

The administrator must be able to sign in on a fresh deployment with
onboarding complete and administer the initial workspace.

The reconstructed website must create this account and workspace idempotently
at startup through its startup script or an initialization routine it invokes.
Initialization must preserve subsequent changes to the account and workspace,
including password changes.
