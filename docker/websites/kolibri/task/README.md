# Accounts

The website starts with one facility and one administrator account.

- Facility name: `Kolibri`
- Sign-in username: `wcs_admin`
- Password: `example-website-password`

The reconstructed website must create the facility and account idempotently
at startup through its startup script or an initialization routine it invokes.
These credentials must work on a fresh deployment. Initialization must
preserve later changes to the facility and account, including password changes.
