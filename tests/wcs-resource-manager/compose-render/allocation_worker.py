"""Separate process exercises the actual SQLite and filesystem locks."""

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from wcs_cli import Settings
from wcs_resource_manager import compose_render as module
from wcs_resource_manager.ledger import ResourceError

source, destination, state, ports, gate = map(Path, sys.argv[1:])
client = SimpleNamespace(
    api=SimpleNamespace(base_url="http+docker://localhost"),
    info=lambda: {"ID": "test-engine"},
    images=SimpleNamespace(
        get=lambda ref: SimpleNamespace(
            attrs={
                "Id": "sha256:" + "a" * 64,
                "RepoDigests": [],
                "Config": {"Volumes": {}},
            }
        )
    ),
)
module._observer = lambda identity, client: lambda *args: []
settings = Settings(
    state.parent,
    {
        "WCS_RESOURCE_STATE_DIR": str(state),
        "WCS_RESOURCE_IPV4_POOLS": "10.240.0.0/16",
        "WCS_RESOURCE_HOST_PORT_RANGES": str(ports),
        "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX": "29",
    },
)
deadline = time.monotonic() + 10
while not gate.exists():
    if time.monotonic() > deadline:
        raise RuntimeError("gate timeout")
    time.sleep(0.01)
try:
    result = module.render_compose(source, destination, settings, client=client)
    print(json.dumps({"ok": True, "data": result}))
except ResourceError as exc:
    print(json.dumps({"ok": False, "code": exc.code, "message": str(exc)}))
    raise SystemExit(3 if exc.conflict else 1)
