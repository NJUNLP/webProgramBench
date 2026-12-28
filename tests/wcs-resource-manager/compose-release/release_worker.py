"""Exercise release in independent processes against the actual local database."""

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from wcs_cli import Settings
from wcs_resource_manager import compose_render as module

directory, state, gate = map(Path, sys.argv[1:])
client = SimpleNamespace(
    api=SimpleNamespace(base_url="http+docker://localhost"),
    info=lambda: {"ID": "test-engine"},
)
module._observer = lambda identity, client: lambda *args: []
settings = Settings(state.parent, {"WCS_RESOURCE_STATE_DIR": str(state)})
deadline = time.monotonic() + 10
while not gate.exists():
    if time.monotonic() > deadline:
        raise RuntimeError("gate timeout")
    time.sleep(0.01)
print(json.dumps(module.release_compose(directory, settings, client=client)))
