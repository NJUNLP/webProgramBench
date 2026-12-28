"""A real second process for lock/SQLite tests. Control uses stdin, not deadlines."""

import json
from pathlib import Path
import sys
from wcs_resource_manager.ledger import Ledger

state, workspace, mode, identity = sys.argv[1:]
ledger = Ledger(Path(state), json.loads(identity), readonly=True)
if mode == "sql":
    from wcs_resource_manager.ledger import WaitingConnection
    import sqlite3

    ledger.db.close()
    ledger.db = sqlite3.connect(
        Path(state) / "ledger.sqlite3",
        timeout=0,
        isolation_level=None,
        factory=WaitingConnection,
    )
print("WAITING", flush=True)
sys.stdin.readline()
if mode == "sql":
    with ledger.transaction():
        print("ACQUIRED", flush=True)
        sys.stdin.readline()
else:
    with ledger.target_lock(workspace, shared=mode == "shared"):
        print("ACQUIRED", flush=True)
        sys.stdin.readline()
ledger.close()
