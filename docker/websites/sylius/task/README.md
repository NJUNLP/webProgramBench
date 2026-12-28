# Accounts

## Administrator account

- Email: `owner@mail.test`
- Username: `owner`
- Password: `example-website-password`

The reconstructed website must create this account idempotently at startup
through its startup script or an initialization routine it invokes. These
credentials must work on a fresh deployment. Initialization must preserve
later changes, including password changes.

# Entry Points

- Home: `/`
- Admin sign-in: `/admin/login`
