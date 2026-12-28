"""Unauthenticated message API for one experiment's Hacker mailboxes."""

import base64
from email import policy
from email.header import decode_header, make_header
from email.parser import BytesParser
import imaplib
import re

import flask
from flask import current_app as app

from mailu import hacker, models


blueprint = flask.Blueprint('hacker_api', __name__)
FOLDER_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,127}$')


def _json_error(status, message):
    return flask.jsonify({'code': status, 'message': message}), status


@blueprint.before_request
def _enabled():
    if not app.config.get('HACKER_ENABLED'):
        return _json_error(404, 'Hacker mailbox mode is disabled')


def _mailbox(email):
    result = hacker.get_mailbox(email)
    if result is None:
        return None, _json_error(404, 'Hacker mailbox not found')
    return result, None


def _imap(email):
    host = app.config.get('IMAP_ADDRESS') or 'imap'
    client = imaplib.IMAP4(
        host=host,
        port=app.config['HACKER_IMAP_PORT'],
    )
    # This connects directly to the backend Dovecot service. Dovecot's passdb
    # permits nopassword only from Mailu's internal SUBNET, so this does not go
    # through (and cannot trigger) the public lazy-claim authentication path.
    client.login(email, 'hacker-internal-api')
    return client


def _header(value):
    if not value:
        return ''
    try:
        return str(make_header(decode_header(value)))
    except (LookupError, UnicodeError):
        return str(value)


def _message_dict(raw, uid, folder, include_raw=False,
                  include_attachments=False, include_body=True):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    text_body = ''
    html_body = ''
    attachments = []

    for part in message.walk():
        if part.is_multipart():
            continue
        payload = part.get_payload(decode=True) or b''
        disposition = part.get_content_disposition()
        filename = _header(part.get_filename())
        content_type = part.get_content_type()
        if disposition == 'attachment' or filename:
            item = {
                'filename': filename,
                'content_type': content_type,
                'size': len(payload),
            }
            if include_attachments:
                item['content_base64'] = base64.b64encode(payload).decode('ascii')
            attachments.append(item)
            continue
        charset = part.get_content_charset() or 'utf-8'
        try:
            decoded = payload.decode(charset, errors='replace')
        except LookupError:
            decoded = payload.decode('utf-8', errors='replace')
        if content_type == 'text/plain' and not text_body:
            text_body = decoded
        elif content_type == 'text/html' and not html_body:
            html_body = decoded

    result = {
        'uid': int(uid),
        'folder': folder,
        'message_id': _header(message.get('Message-ID')),
        'subject': _header(message.get('Subject')),
        'from': _header(message.get('From')),
        'to': _header(message.get('To')),
        'cc': _header(message.get('Cc')),
        'date': _header(message.get('Date')),
        'attachments': attachments,
        'size': len(raw),
    }
    if include_body:
        result['text'] = text_body
        result['html'] = html_body
    if include_raw:
        result['raw_base64'] = base64.b64encode(raw).decode('ascii')
    return result


def _query_bool(name):
    return flask.request.args.get(name, '').lower() in {'1', 'true', 'yes'}


def _folder():
    folder = flask.request.args.get('folder', 'INBOX')
    return folder if FOLDER_RE.fullmatch(folder) else None


def _fetch_messages(email, uid=None):
    folder = _folder()
    if folder is None:
        return None, _json_error(400, 'Invalid IMAP folder')

    page = 1
    per_page = 1
    if uid is None:
        # ``limit`` is retained as an alias for older clients. New clients use
        # explicit page/per_page pagination so mailboxes larger than one page
        # remain fully traversable.
        raw_per_page = flask.request.args.get(
            'per_page', flask.request.args.get('limit', '50'))
        try:
            page = int(flask.request.args.get('page', '1'))
            per_page = int(raw_per_page)
        except ValueError:
            return None, _json_error(
                400, 'page and per_page must be integers')
        if page < 1:
            return None, _json_error(400, 'page must be at least 1')
        if per_page < 1:
            return None, _json_error(
                400, 'per_page must be at least 1')

    include_raw = _query_bool('include_raw')
    include_attachments = _query_bool('include_attachments')
    include_body = not _query_bool('summary')
    client = None
    try:
        client = _imap(email)
        status, selected = client.select(folder, readonly=True)
        if status != 'OK':
            return None, _json_error(404, 'IMAP folder not found')
        if uid is None:
            status, data = client.uid('search', None, 'ALL')
            if status != 'OK':
                raise imaplib.IMAP4.error('UID SEARCH failed')
            uids = data[0].split() if data and data[0] else []
            newest_first = list(reversed(uids))
            offset = (page - 1) * per_page
            selected_uids = newest_first[offset:offset + per_page]
        else:
            if not str(uid).isdigit():
                return None, _json_error(400, 'Message UID must be numeric')
            selected_uids = [str(uid).encode('ascii')]

        messages = []
        for selected_uid in selected_uids:
            status, data = client.uid('fetch', selected_uid, '(RFC822)')
            if status != 'OK':
                continue
            raw = next(
                (item[1] for item in data
                 if isinstance(item, tuple) and len(item) > 1
                 and isinstance(item[1], bytes)),
                None,
            )
            if raw is None:
                continue
            messages.append(_message_dict(
                raw,
                selected_uid.decode('ascii'),
                folder,
                include_raw=include_raw,
                include_attachments=include_attachments,
                include_body=include_body,
            ))
        result = {
            'mailbox': email,
            'folder': folder,
            'total': int(selected[0]) if selected and selected[0] else 0,
            'messages': messages,
        }
        if uid is None:
            total = result['total']
            result.update({
                'page': page,
                'per_page': per_page,
                'pages': (total + per_page - 1) // per_page,
                'has_previous': page > 1,
                'has_next': page * per_page < total,
            })
        return result, None
    except (imaplib.IMAP4.error, OSError) as exc:
        app.logger.exception('Internal IMAP query failed for %s', email)
        return None, _json_error(502, f'Internal IMAP query failed: {exc}')
    finally:
        if client is not None:
            try:
                client.logout()
            except (imaplib.IMAP4.error, OSError):
                pass


def _list_folders(client):
    status, data = client.list()
    if status != 'OK':
        raise imaplib.IMAP4.error('LIST failed')
    folders = []
    for raw in data or []:
        if not raw:
            continue
        value = raw.decode('utf-8', errors='replace')
        match = re.search(r' (?P<name>"(?:[^"\\]|\\.)*"|[^ ]+)$', value)
        if not match:
            continue
        name = match.group('name')
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace(r'\"', '"').replace(r'\\', '\\')
        folders.append(name)
    return folders or ['INBOX']


def _purge_mailbox(email):
    """Delete all messages through Dovecot so filesystem ownership is honored."""
    client = _imap(email)
    removed = 0
    try:
        for folder in _list_folders(client):
            status, selected = client.select(folder, readonly=False)
            if status != 'OK':
                continue
            removed += int(selected[0]) if selected and selected[0] else 0
            status, data = client.uid('search', None, 'ALL')
            if status == 'OK' and data and data[0]:
                uids = data[0].decode('ascii').replace(' ', ',')
                client.uid('store', uids, '+FLAGS.SILENT', r'(\Deleted)')
                client.expunge()
        return removed
    finally:
        try:
            client.logout()
        except (imaplib.IMAP4.error, OSError):
            pass


def _delete_users(users):
    emails = []
    purged_messages = 0
    for user in users:
        if user.global_admin:
            raise ValueError(f'Refusing to delete admin-marked Hacker user {user.email}')
        purged_messages += _purge_mailbox(user.email)
        models.db.session.delete(user)
        emails.append(user.email)
    models.db.session.commit()
    return emails, purged_messages


@blueprint.get('/health')
def health():
    return flask.jsonify({
        'status': 'ok',
        'domain': app.config['DOMAIN'],
        'accounts': models.HackerMailbox.query.count(),
    })


@blueprint.get('/mailboxes')
def mailboxes():
    rows = (models.HackerMailbox.query
            .order_by(models.HackerMailbox.created_at, models.HackerMailbox.email)
            .all())
    return flask.jsonify({
        'count': len(rows),
        'mailboxes': [{
            'email': row.email,
            'claimed': row.claimed,
            'created_at': row.created_at.isoformat() if row.created_at else None,
            'claimed_at': row.claimed_at.isoformat() if row.claimed_at else None,
        } for row in rows],
    })


@blueprint.get('/mailboxes/<path:email>/messages')
def messages(email):
    mailbox, error = _mailbox(email)
    if error:
        return error
    user, _ = mailbox
    result, error = _fetch_messages(user.email)
    return error or flask.jsonify(result)


@blueprint.get('/mailboxes/<path:email>/messages/<uid>')
def message(email, uid):
    mailbox, error = _mailbox(email)
    if error:
        return error
    user, _ = mailbox
    result, error = _fetch_messages(user.email, uid=uid)
    if error:
        return error
    if not result['messages']:
        return _json_error(404, 'Message not found')
    return flask.jsonify(result['messages'][0])


@blueprint.delete('/mailboxes/<path:email>')
def delete_mailbox(email):
    mailbox, error = _mailbox(email)
    if error:
        return error
    user, _ = mailbox
    try:
        emails, purged_messages = _delete_users([user])
    except (imaplib.IMAP4.error, OSError) as exc:
        models.db.session.rollback()
        return _json_error(502, f'Could not purge mailbox through Dovecot: {exc}')
    except ValueError as exc:
        models.db.session.rollback()
        return _json_error(409, str(exc))
    return flask.jsonify({
        'deleted_accounts': emails,
        'purged_messages': purged_messages,
    })


@blueprint.delete('/mailboxes')
def delete_mailboxes():
    metadata = models.HackerMailbox.query.all()
    users = [row.user for row in metadata if row.user is not None]
    try:
        emails, purged_messages = _delete_users(users)
    except (imaplib.IMAP4.error, OSError) as exc:
        models.db.session.rollback()
        return _json_error(502, f'Could not purge mailbox through Dovecot: {exc}')
    except ValueError as exc:
        models.db.session.rollback()
        return _json_error(409, str(exc))
    return flask.jsonify({
        'deleted_accounts': len(emails),
        'purged_messages': purged_messages,
    })
