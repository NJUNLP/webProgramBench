#!/usr/bin/env python3
"""Turn the adapter's public seed values into Kolibri's native provisioning file.

Kolibri's ``initialize()`` calls ``provision_from_file()`` only while the device
is not provisioned (kolibri/utils/main.py:242-252), and it removes the file after
a successful provisioning (kolibri/core/device/utils.py:323-328). Rewriting the
document on every container start is therefore idempotent: once provisioned, the
file is never read again and existing users, roles and settings are preserved.

The document format is the one documented by ``provision_from_file``
(kolibri/core/device/utils.py:330-412).
"""

import json
import os
import stat

INPUT_DIR = os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input")
INPUT = os.path.join(INPUT_DIR, "provided_resource_values.json")
DEFAULT_TARGET = "/kolibri/automatic_provision.json"


def main():
    target = os.environ.get("KOLIBRI_AUTOMATIC_PROVISION_FILE", DEFAULT_TARGET)

    with open(INPUT, encoding="utf-8") as handle:
        resources = json.load(handle)["resources"]

    facility_name = resources["InitialFacility"]["INITIAL_FACILITY_NAME"]
    administrator = resources["InitialAdministratorAccount"]

    document = {
        "facility_name": facility_name,
        "preset": "nonformal",
        "facility_settings": {
            # The preset already enables self-registration; keep the explicit
            # value so the provisioned state matches the declared RSG.
            "learner_can_sign_up": True,
        },
        "device_settings": {
            "language_id": "en",
            "landing_page": "sign-in",
            "allow_guest_access": True,
            "allow_other_browsers_to_connect": True,
            "allow_learner_unassigned_resource_access": True,
            "name": "Kolibri",
        },
        "superuser": {
            "username": administrator["INITIAL_ADMIN_USERNAME"],
            "password": administrator["INITIAL_ADMIN_PASSWORD"],
        },
    }

    directory = os.path.dirname(target)
    if directory:
        os.makedirs(directory, exist_ok=True)

    # The document contains the seed password; keep it private to root.
    descriptor = os.open(
        target,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        stat.S_IRUSR | stat.S_IWUSR,
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False)
    os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)

    # Deliberately do not print any seed value.
    print("Automatic provisioning document ready", flush=True)


if __name__ == "__main__":
    main()
