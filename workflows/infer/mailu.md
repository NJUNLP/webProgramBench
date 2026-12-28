# Read test email with Mailu

Use the isolated experiment mail server at `http://mail.test/api/hacker/v1` to read messages. Use the exact recipient address from the task or from the action you performed. URL-encode the mailbox address in the path, for example `hacker@mail.test` becomes `hacker%40mail.test`. This read interface uses no credentials.

List inbox summaries, newest first:

```bash
mail_api='http://mail.test/api/hacker/v1'
mailbox='hacker%40mail.test'
curl -fsS --header 'Accept: application/json' --get "$mail_api/mailboxes/$mailbox/messages" \
  --data-urlencode 'folder=INBOX' \
  --data-urlencode 'page=1' \
  --data-urlencode 'per_page=20' \
  --data-urlencode 'summary=true'
```

Read a complete message by substituting its UID from the list response. The response can include MIME data and attachments. Message UIDs are local to a mailbox and folder. Use `folder=Sent` in both requests to inspect sent mail.

```bash
uid=123
curl -fsS --header 'Accept: application/json' --get "$mail_api/mailboxes/$mailbox/messages/$uid" \
  --data-urlencode 'folder=INBOX' \
  --data-urlencode 'include_attachments=true' \
  --data-urlencode 'include_raw=true'
```

Mail arrives asynchronously. If you trigger an email, record the newest UID before the action and look for a new message for that recipient. A missing mailbox or an empty list may mean no mail has arrived yet.
