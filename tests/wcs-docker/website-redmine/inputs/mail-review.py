"""Mailbox evidence for two simultaneous instances with the same recipient."""
import hashlib
import json
import sys
import time
import urllib.parse
import check


def snapshot():
    result = []
    messages = check.mail_list(check.ADMIN_EMAIL, missing_ok=True)
    for row in messages.json_messages() if messages else []:
        detail = check.http(check.opener(), 'GET', check.MAIL + '/mailboxes/' +
                            urllib.parse.quote(check.ADMIN_EMAIL, safe='@') + '/messages/' + str(row['uid']))
        assert detail.status == 200
        body = json.loads(detail.text)
        text = (body.get('text') or '') + (body.get('html') or '')
        result.append({'uid': row['uid'], 'body_sha256': hashlib.sha256(text.encode()).hexdigest()})
    return sorted(result, key=lambda r: str(r['uid']))


if sys.argv[1] == 'snapshot':
    print(json.dumps(snapshot()))
else:
    before = check.mail_uids(check.ADMIN_EMAIL)
    trigger = time.time()
    response = check.submit_field(check.opener(), '/account/lost_password', 'mail',
                                  {'mail': check.ADMIN_EMAIL}, check.INITIAL_ADMIN_PASSWORD)
    received = check.wait_new_mail(check.ADMIN_EMAIL, before, trigger, time.time(),
                                  'isolation-password-reset', subject_contains='password')
    assert 'http://website.test/account/lost_password?token=' in received['text'] + received['html']
    print(json.dumps({'recipient': check.ADMIN_EMAIL, 'new_uid': received['uid'],
                      'snapshot': snapshot()}))
