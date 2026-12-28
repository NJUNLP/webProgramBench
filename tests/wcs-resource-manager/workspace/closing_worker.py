import json
from pathlib import Path
import sys
from wcs_resource_manager.ledger import Ledger, ResourceError

state, provider, consumer, mode, identity = sys.argv[1:]
ledger = Ledger(Path(state), json.loads(identity))
print("READY", flush=True)
sys.stdin.readline()
try:
    if mode == "close":
        ledger.begin_closing(provider)
    else:
        network = next(r for r in ledger.graph(provider)[0] if r["kind"] == "network")
        with ledger.transaction():
            ledger.reserve(
                consumer,
                {},
                [{**network, "attributes": {"external": True}}],
                [
                    {
                        "resource_id": network["id"],
                        "project": "consumer",
                        "service": None,
                        "usage": "reference",
                        "details": {},
                    }
                ],
            )
        ledger.confirm(consumer, "reserved", {})
    print(json.dumps({"ok": True}), flush=True)
except ResourceError as exc:
    print(json.dumps({"ok": False, "code": exc.code}), flush=True)
finally:
    ledger.close()
