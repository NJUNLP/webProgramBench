#!/usr/bin/env python3
"""Idempotently seed the CKAN sysadmin account and the DataPusher token.

Account creation follows the same native path as ``ckan user add`` followed by
``ckan sysadmin add``: the initial administrator is created with the
``user_create`` action inside a Flask request context and promoted through the
``User`` model. No row is written with raw SQL.

Existing accounts are never rewritten: the password, profile fields and the
sysadmin flag are left alone, so a stop/up cycle preserves every change made
during an experiment. The sysadmin promotion only happens for the account
created by this run; if the account already exists without the flag, the
script logs a warning instead of restoring it.

The DataPusher token is created once with the native ``api_token_create``
action and cached on the storage volume. Later starts reuse the cached value
and write it back into the ini; this avoids orphan tokens on every container
recreation while still regenerating cleanly when the volume and database are
reset together. If the cache is missing but the database is not, stale tokens
with the reserved name are revoked before a new one is created.
"""

from __future__ import annotations

import json
import os
import re
import sys

from ckan.cli import load_config
from ckan.config.middleware import make_app
from ckan.lib import config_tool
import ckan.logic as logic
import ckan.model as model

INPUT_DIR = os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input")
CKAN_INI = os.environ.get("CKAN_INI", "/srv/app/ckan.ini")
DATAPUSHER_TOKEN_NAME = "datapusher"

NAME_RE = re.compile(r"^[a-zA-Z0-9_\-]{3,255}$")
EMAIL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._%+\-]{0,63}@"
    r"[A-Za-z0-9][A-Za-z0-9.\-]{0,190}\.[A-Za-z]{2,63}$"
)


def log(message: str) -> None:
    print("[ckan-initialize] {}".format(message), file=sys.stderr, flush=True)


def read_values() -> dict[str, str]:
    path = os.path.join(INPUT_DIR, "provided_resource_values.json")
    with open(path, encoding="utf-8") as stream:
        document = json.load(stream)
    values = document["resources"]["InitialAdministratorAccount"]
    username = values["INITIAL_ADMIN_USERNAME"]
    email = values["INITIAL_ADMIN_EMAIL"]
    password = values["INITIAL_ADMIN_PASSWORD"]
    if not NAME_RE.match(username):
        raise SystemExit(
            "INITIAL_ADMIN_USERNAME {!r} does not satisfy CKAN's user name "
            "rule (3-255 letters, digits, underscores or hyphens)".format(
                username
            )
        )
    if not EMAIL_RE.match(email):
        raise SystemExit(
            "INITIAL_ADMIN_EMAIL {!r} is not a valid address".format(email)
        )
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise SystemExit(
            "INITIAL_ADMIN_PASSWORD must be a string of 8-128 characters"
        )
    return {
        "username": username,
        "email": email,
        "password": password,
    }


def ensure_account(app, values: dict[str, str]) -> None:
    username = values["username"]
    user = model.User.get(username)
    created = user is None
    if created:
        # The dictization layer reads current_user for sysadmin-gated fields,
        # exactly like the `ckan user add` command.
        site_user = logic.get_action("get_site_user")(
            {"ignore_auth": True}, {}
        )
        context = {"ignore_auth": True, "user": site_user["name"]}
        data_dict = {
            "name": username,
            "email": values["email"],
            "password": values["password"],
        }
        try:
            with app._wsgi_app.test_request_context():
                logic.get_action("user_create")(context, data_dict)
        except logic.ValidationError as error:
            raise SystemExit(
                "could not create {}: {}".format(
                    username, error.error_dict
                )
            )
        user = model.User.get(username)
        if user is None:
            raise SystemExit(
                "user_create reported success but {} is absent".format(
                    username
                )
            )
        log("created account {!r}".format(user.name))
    else:
        log(
            "account {!r} already exists; password and role left unchanged".format(
                user.name
            )
        )

    # Only the account created by this run is promoted. Re-applying the
    # sysadmin flag on every start would overwrite a role change made during
    # an experiment, which the reset contract forbids (stop/up must preserve
    # business state; only a volume reset restores the initial state).
    if created and not user.sysadmin:
        user.sysadmin = True
        model.Session.add(user)
        model.repo.commit_and_remove()
        log("promoted {!r} to sysadmin".format(username))
    elif user.sysadmin:
        log("account {!r} is a sysadmin".format(username))
    else:
        log(
            "WARNING: account {!r} exists but is not a sysadmin; "
            "leaving it unchanged".format(username)
        )


def ensure_datapusher_token(app, username: str) -> None:
    plugins = app._wsgi_app.config.get("ckan.plugins") or []
    if isinstance(plugins, str):
        plugins = plugins.split()
    if "datapusher" not in plugins:
        log("datapusher plugin is not enabled; no API token needed")
        return

    storage_path = (
        os.environ.get("CKAN_STORAGE_PATH")
        or app._wsgi_app.config.get("ckan.storage_path")
    )
    if not storage_path:
        raise SystemExit(
            "ckan.storage_path is not set; cannot cache the DataPusher token"
        )
    cache_path = os.path.join(storage_path, "datapusher.token")

    if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 0:
        with open(cache_path, encoding="ascii") as stream:
            token = stream.read().strip()
        log("reusing the cached DataPusher token")
    else:
        context = {"ignore_auth": True}
        revoked = 0
        for token_info in logic.get_action("api_token_list")(
            context, {"user": username}
        ):
            if token_info.get("name") != DATAPUSHER_TOKEN_NAME:
                continue
            logic.get_action("api_token_revoke")(
                context, {"jti": token_info["id"]}
            )
            revoked += 1
        token = logic.get_action("api_token_create")(
            context, {"user": username, "name": DATAPUSHER_TOKEN_NAME}
        )["token"]
        os.makedirs(storage_path, exist_ok=True)
        with open(cache_path, "w", encoding="ascii") as stream:
            stream.write(token)
        os.chmod(cache_path, 0o600)
        log(
            "created the DataPusher token (revoked {} stale token(s))".format(
                revoked
            )
        )

    config_tool.config_edit_using_option_strings(
        CKAN_INI,
        ["ckan.datapusher.api_token = {}".format(token)],
        "app:main",
    )


def main() -> None:
    values = read_values()
    app = make_app(load_config(CKAN_INI))
    ensure_account(app, values)
    ensure_datapusher_token(app, values["username"])
    log("initial state ready")


if __name__ == "__main__":
    main()
