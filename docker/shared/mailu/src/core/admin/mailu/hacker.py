"""Lazy test mailboxes within one experiment's Mailu instance.

SMTP/IMAP remain native Mailu protocols. First protocol login claims a mailbox
password; the unauthenticated Hacker HTTP API never claims it.
"""

from datetime import datetime
import secrets

from flask import current_app as app
import sqlalchemy.exc

from mailu import models


def init_app(flask_app):
    flask_app.extensions['hacker_placeholder_hash'] = None


def normalize_email(email):
    return str(email or '').strip().lower()


def eligible(email):
    """Use the Mailu domain directly, without a reserved localpart format."""
    if not app.config.get('HACKER_ENABLED'):
        return False
    localpart, separator, domain = normalize_email(email).rpartition('@')
    return bool(separator and localpart and '@' not in localpart
                and domain == app.config['DOMAIN'].lower())


def is_hacker_user(user_or_email):
    email = getattr(user_or_email, 'email', user_or_email)
    return bool(email and models.HackerMailbox.query.get(normalize_email(email)))


def _placeholder_hash():
    value = app.extensions.get('hacker_placeholder_hash')
    if value is None:
        value = _password_hash(secrets.token_urlsafe(48))
        app.extensions['hacker_placeholder_hash'] = value
    return value


def _password_hash(password):
    return models.User.get_password_context().hash(password)


def enforce_user_invariants(user):
    values = {
        'global_admin': False,
        'enabled': True,
        'enable_imap': True,
        'enable_pop': True,
        'allow_spoofing': True,
        'spam_enabled': False,
        'spam_mark_as_read': False,
        # Native Dovecot quota rule bytes=0 means unlimited storage.
        'quota_bytes': 0,
    }
    changed = False
    for field, value in values.items():
        if getattr(user, field) != value:
            setattr(user, field, value)
            changed = True
    return changed


def _create(email, claimed, password_hash):
    existing = models.User.query.get(email)
    if existing is not None:
        return existing
    if models.Domain.query.get(app.config['DOMAIN']) is None:
        app.logger.error('Cannot create mailbox %s: Mailu domain does not exist', email)
        return None
    user = models.User(email=email, password=password_hash, change_pw_next_login=False)
    enforce_user_invariants(user)
    metadata = models.HackerMailbox(
        email=email, claimed=claimed,
        claimed_at=datetime.utcnow() if claimed else None,
    )
    try:
        models.db.session.add(user)
        models.db.session.add(metadata)
        models.db.session.commit()
    except sqlalchemy.exc.IntegrityError:
        # The email primary key resolves simultaneous delivery/login creation.
        models.db.session.rollback()
        existing = models.User.query.get(email)
        if existing is None:
            raise
        return existing
    return user


def ensure_for_delivery(email):
    email = normalize_email(email)
    user = models.User.query.get(email)
    if user is not None:
        if user.hacker_mailbox is not None and enforce_user_invariants(user):
            models.db.session.commit()
        return user
    if not eligible(email):
        return None
    return _create(email, False, _placeholder_hash())


def _claim_pending(email, password):
    password_hash = _password_hash(password)
    try:
        changed = (
            models.HackerMailbox.query.filter_by(email=email, claimed=False)
            .update({
                models.HackerMailbox.claimed: True,
                models.HackerMailbox.claimed_at: datetime.utcnow(),
            }, synchronize_session=False)
        )
        if changed == 1:
            models.User.query.filter_by(email=email).update({
                # Retain the primary key to avoid Email's onupdate callback
                # attempting to reconstruct it from unchanged columns.
                models.User._email: email,
                models.User.password: password_hash,
                models.User.global_admin: False,
                models.User.enabled: True,
                models.User.enable_imap: True,
                models.User.enable_pop: True,
                models.User.allow_spoofing: True,
                models.User.spam_enabled: False,
                models.User.spam_mark_as_read: False,
                models.User.quota_bytes: 0,
            }, synchronize_session=False)
            models.db.session.commit()
            models.db.session.expire_all()
        else:
            models.db.session.rollback()
    except sqlalchemy.exc.SQLAlchemyError:
        models.db.session.rollback()
        raise
    return models.User.query.get(email)


def prepare_authentication(email, password):
    """Install the first password, then let Mailu verify it normally."""
    email = normalize_email(email)
    user = models.User.query.get(email) if '@' in email else None
    if user is not None:
        metadata = user.hacker_mailbox
        if metadata is not None and enforce_user_invariants(user):
            models.db.session.commit()
        if eligible(email) and metadata is not None and not metadata.claimed and password:
            return _claim_pending(email, password)
        return user
    if not eligible(email) or not password:
        return None
    user = _create(email, True, _password_hash(password))
    if user is not None and user.hacker_mailbox is not None and not user.hacker_mailbox.claimed:
        return _claim_pending(email, password)
    return user


def get_mailbox(email):
    email = normalize_email(email)
    if not eligible(email):
        return None
    metadata = models.HackerMailbox.query.get(email)
    if metadata is None or metadata.user is None or metadata.user.global_admin:
        return None
    return metadata.user, metadata
