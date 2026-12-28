#!/usr/bin/env python3
"""Provision the instance and both accounts before the API starts."""

import json
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, "/code")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "plane.settings.production")

import django  # noqa: E402

django.setup()

from django.test import Client  # noqa: E402
from django.utils import timezone  # noqa: E402

from plane.db.models import Profile, User  # noqa: E402
from plane.license.models import Instance, InstanceAdmin  # noqa: E402

INPUT_DIR = Path(os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input"))
VALUES_PATH = INPUT_DIR / "provided_resource_values.json"

CURRENT_VERSION = os.environ.get("APP_VERSION", "v1.3.1")

# User.last_login_uagent is NOT NULL and the native views read it from the
# request, so the in-process client must behave like a browser here.
CLIENT_HEADERS = {"HTTP_USER_AGENT": "WCS-Initializer/1.0 (Plane adaptation)"}

VALUES = {}


def log(message: str) -> None:
    print(f"initialize: {message}", flush=True)


def fail(message: str) -> None:
    raise SystemExit(f"initialize: ERROR: {message}")


def load_values() -> dict:
    """Load the public experiment values, tolerating a legitimate empty seed."""
    if not VALUES_PATH.exists():
        fail(f"missing {VALUES_PATH}")
    raw = VALUES_PATH.read_bytes()
    if not raw.strip():
        log("provided_resource_values.json is empty; no initial resources to create")
        return {}
    document = json.loads(raw)
    return document.get("resources", {})


def require(resource: str, variable: str) -> str:
    value = VALUES.get(resource, {}).get(variable)
    if not value:
        fail(f"missing value {resource}.{variable}")
    return value


def csrf_token(client: Client) -> str:
    response = client.get("/auth/get-csrf-token/")
    if response.status_code != 200:
        fail(f"GET /auth/get-csrf-token/ returned {response.status_code}")
    return response.json()["csrf_token"]


def ensure_instance() -> Instance:
    instance = Instance.objects.first()
    if instance is not None:
        if not instance.is_setup_done:
            log("instance exists but setup is not marked done; repairing flag later")
        return instance
    instance = Instance.objects.create(
        instance_name="Plane Community Edition",
        instance_id=secrets.token_hex(12),
        current_version=CURRENT_VERSION,
        latest_version=CURRENT_VERSION,
        last_checked_at=timezone.now(),
        is_telemetry_enabled=False,
        is_support_required=False,
    )
    log("created Instance row (telemetry disabled, no GitHub registration call)")
    return instance


def ensure_instance_admin(client: Client, instance: Instance) -> User:
    email = require("InitialInstanceAdmin", "INITIAL_ADMIN_EMAIL").strip().lower()
    user = User.objects.filter(email=email).first()
    if user is not None and InstanceAdmin.objects.filter(user=user, instance=instance).exists():
        log(f"instance administrator {email} already exists")
        if not instance.is_setup_done:
            instance.is_setup_done = True
            instance.save(update_fields=["is_setup_done"])
        return user
    if user is not None and InstanceAdmin.objects.filter(user=user).exists():
        log(f"instance administrator {email} is bound to another instance row")
        return user
    if InstanceAdmin.objects.filter(instance=instance).exists():
        fail("instance already has an administrator but not the configured one")
    if user is not None:
        fail(f"user {email} exists but is not an instance administrator")

    token = csrf_token(client)
    response = client.post(
        "/api/instances/admins/sign-up/",
        data={
            "email": email,
            "password": require("InitialInstanceAdmin", "INITIAL_ADMIN_PASSWORD"),
            "first_name": "WCS",
            "last_name": "Owner",
            "company_name": "WCS",
            # Django BooleanField parses "False" as False; avoid the truthy
            # default so the instance stays telemetry-free.
            "is_telemetry_enabled": "False",
        },
        HTTP_X_CSRFTOKEN=token,
        **CLIENT_HEADERS,
    )
    if response.status_code not in (301, 302):
        fail(f"native instance admin sign-up returned {response.status_code}")

    user = User.objects.filter(email=email).first()
    if user is None:
        fail("native instance admin sign-up did not create the user")
    if not InstanceAdmin.objects.filter(user=user, instance=instance).exists():
        fail("native instance admin sign-up did not create the InstanceAdmin row")
    instance.refresh_from_db()
    if not instance.is_setup_done:
        fail("native instance admin sign-up did not set is_setup_done")
    instance.is_telemetry_enabled = False
    instance.save(update_fields=["is_telemetry_enabled"])
    log(f"created instance administrator {email} through /api/instances/admins/sign-up/")
    return user


def ensure_member(client: Client) -> User:
    email = require("InitialWorkspaceMember", "INITIAL_MEMBER_EMAIL").strip().lower()
    user = User.objects.filter(email=email).first()
    if user is not None:
        log(f"workspace member {email} already exists")
        return user

    token = csrf_token(client)
    response = client.post(
        "/auth/sign-up/",
        data={
            "email": email,
            "password": require("InitialWorkspaceMember", "INITIAL_MEMBER_PASSWORD"),
        },
        HTTP_X_CSRFTOKEN=token,
        **CLIENT_HEADERS,
    )
    if response.status_code not in (301, 302):
        fail(f"native app sign-up returned {response.status_code}")
    user = User.objects.filter(email=email).first()
    if user is None:
        fail("native app sign-up did not create the user")
    if not Profile.objects.filter(user=user).exists():
        fail("native app sign-up did not create the Profile row")
    log(f"created ordinary member {email} through /auth/sign-up/")
    return user


def ensure_storage() -> None:
    """Create the uploads bucket and its browser CORS policy, failing loudly."""
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError

    bucket = os.environ.get("AWS_S3_BUCKET_NAME")
    endpoint = os.environ.get("AWS_S3_ENDPOINT_URL")
    if not bucket or not endpoint:
        fail("AWS_S3_BUCKET_NAME/AWS_S3_ENDPOINT_URL are required")
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY"),
        region_name=os.environ.get("AWS_REGION"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    try:
        client.head_bucket(Bucket=bucket)
        log(f"bucket {bucket} already exists")
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchBucket", "NotFound"):
            client.create_bucket(Bucket=bucket)
            log(f"created bucket {bucket}")
        else:
            fail(f"cannot check bucket {bucket}: {error}")
    try:
        client.put_bucket_cors(
            Bucket=bucket,
            CORSConfiguration={
                "CORSRules": [
                    {
                        "AllowedOrigins": [os.environ.get("WEB_URL", "http://website.test")],
                        "AllowedMethods": ["GET", "PUT", "POST", "DELETE", "HEAD"],
                        "AllowedHeaders": ["*"],
                        "ExposeHeaders": ["ETag"],
                        "MaxAgeSeconds": 3600,
                    }
                ]
            },
        )
        log(f"set browser CORS policy on bucket {bucket}")
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in ("NotImplemented", "MethodNotAllowed"):
            log(f"storage backend does not expose PutBucketCors ({code}); continuing without it")
        else:
            fail(f"cannot set bucket CORS: {error}")


def main() -> None:
    global VALUES
    VALUES = load_values()
    if not VALUES:
        log("nothing to initialize")
        return

    instance = ensure_instance()
    client = Client(enforce_csrf_checks=True)
    ensure_instance_admin(client, instance)
    ensure_member(client)
    ensure_storage()
    log("initial state is ready")


if __name__ == "__main__":
    main()
