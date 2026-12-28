"""Translate one WCS invocation into Prefect's native settings context."""

from contextlib import contextmanager
import logging
from pathlib import Path
import os

import httpx
import prefect.settings as native
from prefect.client.orchestration import get_client
from tenacity import Retrying, before_sleep_log, retry_if_exception, stop_after_attempt, wait_random_exponential
from wcs_cli import SettingsError


logger = logging.getLogger(__name__)
TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


@contextmanager
def prefect_context(settings, *, require_api=False):
    updates = {}
    for key, value in settings.values.items():
        if key.startswith("PREFECT_") and value is not None and hasattr(native, key):
            if key == "PREFECT_HOME":
                value = str((settings.cwd / Path(value)).resolve())
            updates[getattr(native, key)] = value
    # A WCS workflow always belongs to an explicitly configured persistent API.
    updates[native.PREFECT_SERVER_ALLOW_EPHEMERAL_MODE] = False
    with native.temporary_settings(updates=updates) as config:
        if require_api and not config.api.url:
            raise SettingsError("Set PREFECT_API_URL to a persistent Prefect server")
        yield config


def subprocess_environment(config):
    return {**os.environ, **config.to_environment_variables(exclude_unset=True)}


@contextmanager
def client(settings):
    with prefect_context(settings, require_api=True):
        with get_client(
            sync_client=True, httpx_settings={"timeout": None}
        ) as connection:
            yield connection


def _raise_transient_status(response):
    if response.status_code in TRANSIENT_STATUS_CODES:
        response.raise_for_status()


def _transient_error(error):
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in TRANSIENT_STATUS_CODES
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError,
                              httpx.RemoteProtocolError, httpx.ProxyError))


def read_for_coordinator(settings, read):
    """Retry a status read up to five times, including initial connection failures."""
    # Use the native finite request timeout. Count failed responses before the
    # Prefect client can apply its own backoff or maintenance retry behavior.
    with prefect_context(settings, require_api=True), native.temporary_settings(
        updates={native.PREFECT_CLIENT_MAX_RETRIES: 0}
    ):
        for attempt in Retrying(
            retry=retry_if_exception(_transient_error), stop=stop_after_attempt(6),
            wait=wait_random_exponential(multiplier=2, min=1, max=30),
            before_sleep=before_sleep_log(logger, logging.WARNING), reraise=True,
        ):
            with attempt, get_client(
                sync_client=True, httpx_settings={"event_hooks": {"response": [_raise_transient_status]}}
            ) as connection:
                return read(connection)
