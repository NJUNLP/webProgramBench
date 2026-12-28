"""Exercise interactive output and machine-readable routing without a registry."""

from io import StringIO
import json
import sys
from unittest.mock import Mock

from docker.errors import ImageNotFound
import pytest
from rich.text import Text

from wcs_baseboard import images, terminal
from wcs_baseboard.cli import main


def use_terminal(monkeypatch):
    stream = StringIO()
    stream.isatty = lambda: True
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "100")
    return stream


def test_live_pull(tmp_path, monkeypatch):
    screen = use_terminal(monkeypatch)
    monkeypatch.chdir(tmp_path)
    engine = Mock()
    monkeypatch.setattr(images, "docker_connection", lambda: engine)
    api = engine.client.return_value.api
    pin = "ghcr.io/test/tool@sha256:" + "1" * 64
    catalog = tmp_path / "images"
    catalog.mkdir()
    (catalog / "example.json").write_text(json.dumps({"a:1": pin, "b:1": pin}))
    api.inspect_image.side_effect = [
        ImageNotFound("missing"), ImageNotFound("missing"),
        {"Id": "one"}, {"Id": "one"}, {"Id": "one"}, {"Id": "one"},
    ]

    def events():
        for phase in ("Downloading", "Extracting"):
            yield {"id": "abcd", "status": phase, "progressDetail": {"current": 500000, "total": 2000000}}
            view = terminal._active.get()
            view.live.refresh()
            frame = Text.from_ansi(screen.getvalue()).plain
            assert phase in frame and "0.5/2.0 MB" in frame and "0/2" in frame
        yield {"id": "abcd", "status": "Pull complete"}
        assert view.pulls.tasks[0].fields["status"] == "abcd Pull complete"

    api.pull.return_value = events()
    assert main(["image", "pull", "example"]) == 0
    output = Text.from_ansi(screen.getvalue()).plain
    assert "Cached" in output and "b:1" in output and "2 images" in output
    assert api.pull.call_count == 1
    assert terminal._active.get() is None


@pytest.mark.parametrize("options", [
    ["-o", "human"], ["--output=json"], ["-oevent"],
    ["-o", "human", "-o", "json=result.json", "-o", "event=events.jsonl"],
])
def test_explicit_output(tmp_path, monkeypatch, options):
    screen = use_terminal(monkeypatch)
    monkeypatch.chdir(tmp_path)
    command = ["image", "set-registry", "ghcr.io/example"]
    args = options + command if len(options) == 1 else command + options
    assert main(args) == 0
    text = screen.getvalue()
    assert "\x1b" not in text
    if "human" in options:
        assert text == ".env  ghcr.io/example\n"
    else:
        assert all(json.loads(line) for line in text.splitlines())
    if len(options) > 2:
        result = json.loads((tmp_path / "result.json").read_text())
        assert json.loads((tmp_path / "events.jsonl").read_text().splitlines()[-1])["data"]["result"] == result


def test_redirect_and_error(tmp_path, monkeypatch):
    screen = use_terminal(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert main(["image", "pull", "missing"]) == 1
    assert "No digest files" in screen.getvalue()
    assert terminal._active.get() is None
    stream = StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    assert main(["image", "set-registry", "ghcr.io/example"]) == 0
    assert stream.getvalue() == ".env  ghcr.io/example\n"


def test_interrupted_push_restores_cursor(tmp_path, monkeypatch):
    screen = use_terminal(monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("WCS_IMAGE_REGISTRY=ghcr.io/example\n")
    engine = Mock()
    monkeypatch.setattr(images, "docker_connection", lambda: engine)
    api = engine.client.return_value.api
    api.inspect_image.return_value = {"Id": "one"}

    def events():
        yield {"id": "abcd", "status": "Pushing", "progressDetail": {"current": 1234}}
        terminal._active.get().live.refresh()
        raise KeyboardInterrupt

    api.push.return_value = events()
    assert main(["image", "publish", "example", "--out", "pins.json"]) == 130
    text = screen.getvalue()
    assert "Pushing" in text and "Command interrupted" in text and "\x1b[?25h" in text
    assert terminal._active.get() is None and not (tmp_path / "pins.json").exists()
