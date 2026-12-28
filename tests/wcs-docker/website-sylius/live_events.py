"""Verify actual streamed WCS log events before a retained-site command completes."""
import json
import subprocess
import sys
import time
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
from scene import EXPERIMENT, OUTPUT, WORK  # noqa: E402


def main():
    output = OUTPUT / "accept-supervisor"
    output.mkdir(parents=True, exist_ok=True)
    result = output / "live-result.json"
    events = output / "live-events.jsonl"
    for path in (result, events):
        path.unlink(missing_ok=True)
    command = [
        sys.executable, "-m", "wcs_exp", "exec", str(EXPERIMENT),
        "website/target", "-o", "human", "-o", f"json={result}",
        "-o", f"event={events}", "--", "sh", "-c",
        "printf 'SYLIUS_LIVE_BEGIN\\n'; sleep 15; printf 'SYLIUS_LIVE_END\\n'",
    ]
    print("[test] Real event streaming during a read-only 15-second site command", flush=True)
    print("Command:", command, flush=True)
    observed = None
    with (output / "live-human.log").open("w") as log:
        process = subprocess.Popen(command, cwd=WORK, stdout=log, stderr=subprocess.STDOUT)
        while process.poll() is None:
            rows = []
            if events.exists():
                for line in events.read_text().splitlines():
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass  # An incomplete live trailing write is not a complete event.
            begin = [r for r in rows if r.get("type") == "wcs.command.log"
                     and "SYLIUS_LIVE_BEGIN" in r.get("data", {}).get("text", "")]
            end = [r for r in rows if "SYLIUS_LIVE_END" in r.get("data", {}).get("text", "")]
            if observed is None and begin and not end and not result.exists():
                observed = {"event_id": begin[0]["id"], "observed_at": time.time(),
                            "process_running": True, "result_absent": True,
                            "end_marker_absent": True}
            time.sleep(0.1)
    print((output / "live-human.log").read_text(), end="")
    assert process.returncode == 0, process.returncode
    assert observed, "No live begin event was seen before command completion"
    final = json.loads(result.read_text())
    terminal = json.loads(events.read_text().splitlines()[-1])
    assert final["status"] == "ok", final
    assert terminal["type"] == "wcs.command.finished", terminal
    assert terminal["data"]["result"] == final
    observed.update(passed=True, terminal_matches_json=True, exit_code=process.returncode)
    (output / "live-verification.json").write_text(json.dumps(observed, indent=2) + "\n")
    print("[PASS] Live log event preceded business completion; terminal JSON/event match")


if __name__ == "__main__":
    main()
