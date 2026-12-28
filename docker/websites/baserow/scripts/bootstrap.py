"""Provision the initial Baserow account and empty workspace via native APIs."""

import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


API_URL = "http://api:8000/api"
INITIAL_VALUES = Path("/opt/wcs/input/provided_resource_values.json")
COMPLETED = Path("/var/lib/wcs-exports/bootstrap-complete")
OPENER = build_opener(ProxyHandler({}))


def request(method, path, body=None, *, token=None):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    if token:
        headers["Authorization"] = f"JWT {token}"

    try:
        with OPENER.open(Request(API_URL + path, data, headers, method=method), timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"Baserow bootstrap: {method} {path} returned HTTP {error.code}") from None


def main():
    first_signup = request("GET", "/settings/")["show_admin_signup_page"]
    if not first_signup and COMPLETED.is_file():
        print("Baserow bootstrap already completed.")
        return

    resources = json.loads(INITIAL_VALUES.read_text())["resources"]
    admin = resources["AdminAccount"]
    credentials = {"email": admin["ADMIN_ACCOUNT_EMAIL"], "password": admin["ADMIN_ACCOUNT_PASSWORD"]}
    if first_signup:
        COMPLETED.unlink(missing_ok=True)
        request("POST", "/user/", {**credentials, "name": "WCS Administrator", "language": "en"})

    session = request("POST", "/user/token-auth/", credentials)
    if not session["user"]["is_staff"]:
        raise RuntimeError("Baserow bootstrap account lacks instance administrator privileges.")
    token = session["access_token"]

    name = resources["Workspace"]["INITIAL_WORKSPACE_NAME"]
    workspaces = request("GET", "/workspaces/", token=token)
    if not any(workspace["name"] == name for workspace in workspaces):
        request("POST", "/workspaces/", {"name": name}, token=token)
    if not session["user"]["completed_onboarding"]:
        account = request("PATCH", "/user/account/", {"completed_onboarding": True}, token=token)
        if not account["completed_onboarding"]:
            raise RuntimeError("Baserow did not save the completed onboarding state.")

    COMPLETED.touch()
    print("Baserow administrator and empty workspace initialized.")


if __name__ == "__main__":
    main()
