"""Initialize an Immich experiment through the application's own API."""

import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


API_URL = "http://api:2283/api"
INITIAL_VALUES = Path("/opt/wcs/input/provided_resource_values.json")
OPENER = build_opener(ProxyHandler({}))


def request(method, path, body=None, *, token=None):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        with OPENER.open(Request(API_URL + path, data, headers, method=method), timeout=15) as response:
            return None if response.status == 204 else json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"Immich bootstrap: {method} {path} returned HTTP {error.code}") from None


def main():
    state = request("GET", "/server/config")
    if state["isOnboarded"]:
        print("Immich onboarding is already complete.")
        return

    values = json.loads(INITIAL_VALUES.read_text())["resources"]["AdminAccount"]
    credentials = {"email": values["ADMIN_ACCOUNT_EMAIL"], "password": values["ADMIN_ACCOUNT_PASSWORD"]}
    if not state["isInitialized"]:
        request("POST", "/auth/admin-sign-up", {**credentials, "name": "WCS Administrator"})

    token = request("POST", "/auth/login", credentials)["accessToken"]
    try:
        config = request("GET", "/system-config", token=token)
        if not (config["map"]["enabled"] and config["newVersionCheck"]["enabled"]):
            config["map"]["enabled"] = True
            config["newVersionCheck"]["enabled"] = True
            request("PUT", "/system-config", config, token=token)

        request("PATCH", "/users/me/preferences", {"cast": {"gCastEnabled": False}}, token=token)
        request("PUT", "/users/me/onboarding", {"isOnboarded": True}, token=token)
        # Mark the server complete last so interrupted initialization can resume.
        request("POST", "/system-metadata/admin-onboarding", {"isOnboarded": True}, token=token)
    finally:
        request("POST", "/auth/logout", token=token)

    print("Immich administrator and onboarding initialized.")


if __name__ == "__main__":
    main()
