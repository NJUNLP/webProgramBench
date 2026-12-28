# Accounts

The following account and collective are created when the website first starts:

- Collective: `wcs-mail`
- Username: `tester`
- Sign-in name: `wcs-mail/tester`
- Password: `example-test-website-password`

The account owns two preconfigured mail connections:

- SMTP: `mailu-smtp` at `mail.test:25`, without authentication or TLS.
- IMAP: `mailu-imap` at `mail.test:143`, without TLS.
- SMTP sender and IMAP username: `mail-tester@mail.test`
- IMAP password: `example-test-mailbox-password`

The reconstructed website must create the collective, account, and mail
connections idempotently at startup through its startup script or an
initialization routine it invokes. The same credentials must work on a fresh
deployment. Preserve later changes to the account and mail settings across
restarts.
