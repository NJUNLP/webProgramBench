# Accounts

The following initial account is created when the website first starts:

- Sign-in name: `admin`
- Password: `example-website-password`

The reconstructed website must create this initial account at startup —
idempotently, from its start script or an initialization routine it invokes —
so that the same credentials work for sign-in on a fresh deployment.
Initialization must not overwrite later changes to the account, such as a
changed password.