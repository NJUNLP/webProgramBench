#!/usr/bin/env python3
"""Idempotent initializer for the GreaterWMS experiment.

GreaterWMS has no install-time seed: a fresh database contains only the
post_migrate reference rows (7 staff types and 4 bin properties, written by the
upstream app config) and the xlsx templates generated when the greaterwms
package is imported. Every account, company, warehouse and business row is
created by the public POST /register/ flow, which is exercised by the tests
rather than pre-seeded here.

This initializer therefore:

* verifies that the adapter inputs exist. The initial RSG describes the
  dictionary rows written by post_migrate; there are no supplied values;
* waits for the native PostgreSQL connection and verifies that migrations have
  already been applied.

It never inserts users, roles, tenants or business rows, and it never overwrites
existing content, so running it again is a no-op. No raw SQL is used for data
creation; the database is only queried for readiness.
"""

import os
import sys
import time

APP_ROOT = os.environ.get("WCS_APP_ROOT", "/GreaterWMS")
INPUT_DIR = os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input")
EXPECTED_INPUTS = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
READY_ATTEMPTS = 90
READY_DELAY_SECONDS = 2

sys.path.insert(0, APP_ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "greaterwms.wcs_settings")


def fail(message):
    print("initialize: ERROR: " + message, file=sys.stderr, flush=True)
    raise SystemExit(1)


def verify_initial_inputs():
    for name in EXPECTED_INPUTS:
        path = os.path.join(INPUT_DIR, name)
        if not os.path.isfile(path):
            fail("required input file is missing: " + path)
        if name != "initial_rsg.json" and os.path.getsize(path):
            fail(
                "input file must be empty because this site supplies no "
                "initial variable values: " + path
            )


def wait_for_database():
    import django

    django.setup()
    from django.db import connections

    connection = connections["default"]
    if connection.vendor != "postgresql":
        fail(
            "default database vendor is {0!r}; this adapter requires PostgreSQL "
            "and refuses to initialize against another engine".format(connection.vendor)
        )
    last_error = None
    for attempt in range(1, READY_ATTEMPTS + 1):
        try:
            connection.ensure_connection()
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_database(), current_user")
                database, user = cursor.fetchone()
                cursor.execute("SELECT to_regclass('public.django_migrations')")
                migrations_table = cursor.fetchone()[0]
            if migrations_table is None:
                fail(
                    "django_migrations does not exist; the entrypoint must run "
                    "'manage.py migrate' before the initializer"
                )
            print(
                "initialize: PostgreSQL ready (database={0}, user={1}, migrations applied)".format(
                    database, user
                ),
                flush=True,
            )
            return
        except SystemExit:
            raise
        except Exception as exc:  # connection and catalog errors during startup
            last_error = exc
            connection.close()
            if attempt == READY_ATTEMPTS:
                break
            if attempt == 1 or attempt % 10 == 0:
                print(
                    "initialize: waiting for PostgreSQL (attempt {0}/{1}): {2}".format(
                        attempt, READY_ATTEMPTS, exc
                    ),
                    flush=True,
                )
            time.sleep(READY_DELAY_SECONDS)
    fail("PostgreSQL did not become ready: {0!r}".format(last_error))


def main():
    verify_initial_inputs()
    wait_for_database()
    print("initialize: post_migrate dictionaries ready; no business records to seed", flush=True)


if __name__ == "__main__":
    main()
