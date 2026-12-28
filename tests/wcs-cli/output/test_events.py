import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path

import pytest
from wcs_cli import emit, run_cli
from wcs_cli.events import decode_event
from wcs_cli.output import _Outputs

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("event_demo", HERE / "demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


@pytest.mark.parametrize("code", [0, 1, 2, 3, 130])
def test_events_are_visible_before_return_and_share_final_result(
    tmp_path, capsys, code
):
    path, other, result = (
        tmp_path / name for name in ("events.jsonl", "copy.jsonl", "result.json")
    )
    calls = []

    def execute(args):
        calls.append(1)
        emit("log", stream="stdout", text="你好\nsecond line")
        # The business has not returned yet. Read the actual file from another thread.
        with ThreadPoolExecutor() as pool:
            observed = pool.submit(path.read_text).result()
        rows = [decode_event(line) for line in observed.splitlines()]
        assert [row["type"] for row in rows] == [
            "wcs.command.started",
            "wcs.command.log",
        ]
        assert not result.exists()
        return demo.document("output", "ok", {"message": "done", "resources": []}), code

    assert (
        run_cli(
            [
                "-o",
                "human",
                "-o",
                f"json={result}",
                "-o",
                f"event={path}",
                "-o",
                f"event={other}",
            ],
            parser=demo.parser(),
            execute=execute,
            document=demo.document,
            human=demo.human,
        )
        == code
    )
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert path.read_bytes() == other.read_bytes()
    assert calls == [1]
    assert rows[-1]["data"] == {
        "exit_code": code,
        "result": json.loads(result.read_text()),
    }
    assert len({row["id"] for row in rows}) == 3
    assert "done" in capsys.readouterr().out


def test_pure_event_stdout_and_parameter_error(capsys):
    def forbidden(args):
        pytest.fail("business executed")

    assert (
        run_cli(
            ["--bad", "-o", "event"],
            parser=demo.parser(),
            execute=forbidden,
            document=demo.document,
            human=demo.human,
        )
        == 2
    )
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(rows) == 1
    assert rows[0]["data"]["result"]["errors"][0]["code"] == "usage_error"


def test_parallel_event_rows_and_mixed_stdout(tmp_path, capsys):
    path = tmp_path / "events.jsonl"

    def execute(args):
        with ThreadPoolExecutor() as pool:
            futures = [
                pool.submit(
                    copy_context().run, emit, "log", text=f"{i}\n", stream="stdout"
                )
                for i in range(80)
            ]
            for future in futures:
                future.result()
        return demo.document("output", "ok", {"message": "done", "resources": []}), 0

    assert (
        run_cli(
            ["-o", "human", "-o", "event", "-o", f"event={path}"],
            parser=demo.parser(),
            execute=execute,
            document=demo.document,
            human=demo.human,
        )
        == 0
    )
    assert len([decode_event(line) for line in path.read_text().splitlines()]) == 82
    assert "Output routing demonstration" in capsys.readouterr().out


def test_event_failure_preserves_written_prefix_and_does_not_replay(
    tmp_path, monkeypatch, capsys
):
    path = tmp_path / "events.jsonl"
    calls = []
    original = _Outputs.event

    def observer(self, event):
        if event["type"] == "wcs.command.log":
            self.files[path].close()
        original(self, event)

    monkeypatch.setattr(_Outputs, "event", observer)

    def execute(args):
        calls.append(1)
        emit("log", text="side effect completed")
        return demo.document("output", "ok", {"message": "done", "resources": []}), 0

    assert (
        run_cli(
            ["-o", "json", "-o", f"event={path}"],
            parser=demo.parser(),
            execute=execute,
            document=demo.document,
            human=demo.human,
        )
        == 1
    )
    assert calls == [1]
    assert json.loads(path.read_text())["type"] == "wcs.command.started"
    capture = capsys.readouterr()
    assert json.loads(capture.out)["status"] == "ok"
    assert "output_failed" in capture.err


def test_event_prepare_failure_prevents_business(tmp_path, capsys):
    def forbidden(args):
        pytest.fail("business executed")

    assert (
        run_cli(
            ["-o", "event", "-o", f"event={tmp_path / 'missing/file'}"],
            parser=demo.parser(),
            execute=forbidden,
            document=demo.document,
            human=demo.human,
        )
        == 1
    )
    assert (
        json.loads(capsys.readouterr().out)["data"]["result"]["errors"][0]["code"]
        == "output_failed"
    )


def test_make_event_replaces_unserializable_payload_with_placeholders():
    from wcs_cli.events import make_event

    event = make_event(
        "urn:test",
        "wcs.command.log",
        {"blob": b"\x00\x01\x02\x03\x04", "path": Path("/tmp/x"), "nil": None},
    )
    assert event["type"] == "wcs.command.log"
    assert event["data"] == {"blob": "[5 Bytes]", "path": "/tmp/x", "nil": None}


def test_make_event_accepts_missing_data():
    from wcs_cli.events import make_event

    event = make_event("urn:test", "wcs.command.log", None)
    assert event["type"] == "wcs.command.log"
    assert "data" not in event
