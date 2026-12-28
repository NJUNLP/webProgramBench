# Accounts

On first startup, the website creates one administrator account and a company
workspace named `Crater`. The administrator owns this workspace.

- Sign-in email: `owner@mail.test`
- Password: `example-website-password`

The reconstructed website must create the account and workspace idempotently
at startup through its startup script or an initialization routine it invokes.
The same credentials must work on a fresh deployment. Initialization must
preserve later changes to the account and workspace, including password changes.
