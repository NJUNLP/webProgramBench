"""Describe the local databases named by the workspace connection URLs."""

from dataclasses import dataclass, field
from ipaddress import ip_address
from urllib.parse import unquote

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from wcs_cli import SettingsError

PREFECT_URL = "PREFECT_SERVER_DATABASE_CONNECTION_URL"
RESOURCE_URL = "WCS_RESOURCE_DATABASE_URL"


@dataclass(frozen=True)
class Database:
    setting: str
    name: str
    user: str
    password: str = field(repr=False)


def configured_databases(settings):
    endpoints = set()
    databases = []
    has_postgres = False
    roles = {}
    owners = {}
    for setting in (PREFECT_URL, RESOURCE_URL):
        if not (value := settings.values.get(setting)):
            continue
        try:
            url = make_url(value)
            port = url.port if url.port is not None else 5432
        except (ArgumentError, ValueError):
            raise SettingsError(f"{setting} must be a valid database URL") from None
        if url.get_backend_name() not in ("postgresql", "postgres"):
            continue
        has_postgres = True
        host = url.query.get("host", url.host)
        port = url.query.get("port", port)
        if host == "localhost":
            host = "127.0.0.1"
        try:
            address = ip_address(host)
        except ValueError:
            continue
        if not address.is_loopback:
            continue
        try:
            port = int(port)
        except (TypeError, ValueError):
            raise SettingsError(f"{setting} must specify one local PostgreSQL port") from None
        if not 1 <= port <= 65535:
            raise SettingsError(f"{setting} port must be in 1..65535")
        name = url.database or ""
        if setting == RESOURCE_URL:
            name = unquote(name)
        if not name or not url.username or not url.password:
            raise SettingsError(f"{setting} must specify a database, username, and password")
        if url.username in roles and roles[url.username] != url.password:
            raise SettingsError("Local PostgreSQL URLs give different passwords for the same role")
        if name in owners and owners[name] != url.username:
            raise SettingsError("Local PostgreSQL URLs specify different owners for the same database")
        endpoints.add((str(address), port))
        roles[url.username] = url.password
        owners[name] = url.username
        databases.append(Database(setting, name, url.username, url.password))
    if len(endpoints) > 1:
        raise SettingsError("Local PostgreSQL URLs must use the same address and port for one baseboard container")
    return next(iter(endpoints), (None, None)), databases, has_postgres
