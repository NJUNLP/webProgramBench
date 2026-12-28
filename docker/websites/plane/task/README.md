# Accounts

## Instance administrator

- Email: `owner@mail.test`
- Password: `WcsPlane!9xK2mVq7Lr4Tz`

## Workspace member

- Email: `member@mail.test`
- Password: `WcsMember!7tR4nZq2Pv8Kx`

The reconstructed website must create both accounts idempotently at startup
through its startup script or an initialization routine it invokes. These
credentials must work on a fresh deployment. Initialization must preserve
later changes, including password changes.

# Entry Points

- Home: `/`
- God Mode: `/god-mode/`
