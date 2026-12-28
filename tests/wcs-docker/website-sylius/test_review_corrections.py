"""Focused, offline regressions for the independent review's audit-trail findings.

Docker inventories and mail are synthetic; no reset, browser, SMTP, database,
container operation or runtime-acceptance claim is made by these tests.
"""
import ast
import importlib.util
import json
import re
import time
from html import unescape
from pathlib import Path
from types import ModuleType, SimpleNamespace
from urllib.parse import quote
from unittest.mock import Mock

import pytest

SCENE = Path(__file__).resolve().parent
GROUPS = ("infra", "mail", "website", "analysis", "ground", "display")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def scene(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCENE.parents[1]))
    module = load(SCENE / "scene.py", "sylius_scene_review")
    monkeypatch.setattr(module, "OUTPUT", tmp_path)
    monkeypatch.setattr(module, "WORK", tmp_path / "absent-work")
    for filename, instance in (("render.json", "first"), ("render-second.json", "second")):
        document = {"data": {"projects": [
            {"group": group, "name": f"wcs-{instance}-{group}"} for group in GROUPS
        ]}}
        (tmp_path / filename).write_text(json.dumps(document))
    client = Mock()
    for resource in ("containers", "networks", "volumes"):
        getattr(client, resource).list.return_value = []
    monkeypatch.setattr(module, "docker_connection", lambda: SimpleNamespace(client=lambda: client))
    return module, client


def test_two_renders_verify_all_twelve_project_names(scene):
    module, client = scene
    module.Scene()._assert_released()  # Assertion helper only; reset is NOT invoked.
    expected = {f"com.docker.compose.project=wcs-{instance}-{group}"
                for instance in ("first", "second") for group in GROUPS}
    for resource in ("containers", "networks", "volumes"):
        calls = getattr(client, resource).list.call_args_list
        assert len(calls) == 12
        assert {call.kwargs["filters"]["label"] for call in calls} == expected
    client.close.assert_called_once()


@pytest.mark.parametrize("resource", ["containers", "networks", "volumes"])
@pytest.mark.parametrize("instance", ["first", "second"])
def test_leak_in_either_instance_fails_ownership_check(scene, resource, instance):
    module, client = scene
    leak = f"com.docker.compose.project=wcs-{instance}-website"
    getattr(client, resource).list.side_effect = lambda **kwargs: (
        ["synthetic-leak"] if kwargs["filters"]["label"] == leak else []
    )
    with pytest.raises(AssertionError):
        module.Scene()._assert_released()


def test_repeated_project_name_is_checked_once(scene):
    module, client = scene
    path = module.OUTPUT / "render.json"
    document = json.loads(path.read_text())
    document["data"]["projects"].append(document["data"]["projects"][0])
    path.write_text(json.dumps(document))
    module.Scene()._assert_released()
    assert client.containers.list.call_count == 12


@pytest.fixture
def checks():
    # Execute the actual function bodies without importing Ground-only browser/
    # database dependencies into the host test environment. External boundaries
    # are replaced below; no network or container dependency is installed/run.
    path = SCENE / "inputs/check.py"
    tree = ast.parse(path.read_text())
    names = {"mail_body", "mail_receipt_name", "new_mail", "reset_link"}
    selected = [node for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in selected} == names
    module = ModuleType("sylius_mail_checks_review")
    module.__dict__.update(json=json, re=re, time=time, unescape=unescape, quote=quote,
                           LOCALE="/en_US")
    for name in ("mail_messages", "save", "get", "dom", "find_form", "submit"):
        setattr(module, name, Mock(side_effect=AssertionError(f"Unmocked boundary: {name}")))
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), module.__dict__)
    return module


def test_receipt_name_keys_recipient_phase_uid_and_is_path_safe(checks):
    args = ("member@mail.test", "business-password-reset", "/forgotten-password/", 3)
    baseline = checks.mail_receipt_name(*args)
    assert baseline == "mail-member%40mail.test-business-password-reset-forgotten-password-uid-3"
    assert checks.mail_receipt_name(args[0], "stale-reset-setup", args[2], args[3]) != baseline
    assert checks.mail_receipt_name(*args[:3], 4) != baseline
    assert checks.mail_receipt_name("member@other.test", *args[1:]) != baseline
    assert "/" not in checks.mail_receipt_name("../mail@test", "../phase", "/a/b/", "../uid")


def test_used_reset_and_stale_reset_keep_distinct_raw_receipts(checks, monkeypatch, tmp_path):
    email = "member@mail.test"

    def message(uid, token):
        link = f"http://website.test/en_US/forgotten-password/{token}"
        return {"uid": uid, "to": [email], "subject": "Reset password",
                "text": f"Use {link}", "html": f'<a href="{link}">Reset</a>'}

    old, used, stale = message(1, "old"), message(3, "used"), message(4, "stale")
    messages = Mock(side_effect=[[old, used], [old, used, stale]])
    monkeypatch.setattr(checks, "mail_messages", messages)
    writes = []

    def save(name, value):
        path = tmp_path / (name + ".json")
        assert not path.exists(), "A receipt would overwrite earlier evidence"
        path.write_text(json.dumps(value))
        writes.append(path)

    monkeypatch.setattr(checks, "save", save)
    first = checks.new_mail(email, {"1"}, "/forgotten-password/", phase="business-password-reset")
    before_bytes = writes[0].read_bytes()
    second = checks.new_mail(email, {"1", "3"}, "/forgotten-password/", phase="stale-reset-setup")
    assert first["receipt"] != second["receipt"]
    assert writes[0].read_bytes() == before_bytes
    for result, raw, before, phase in (
        (first, used, ["1"], "business-password-reset"),
        (second, stale, ["1", "3"], "stale-reset-setup"),
    ):
        receipt = json.loads((tmp_path / result["receipt"]).read_text())
        assert receipt["message"] == raw
        assert receipt["body"] == checks.mail_body(raw)
        assert receipt["link"] == result["link"]
        assert receipt["uid"] == raw["uid"]
        assert receipt["before_uids"] == before
        assert receipt["phase"] == phase
        assert str(receipt["uid"]) not in receipt["before_uids"]
    assert messages.call_count == 2


@pytest.mark.parametrize("phase", ["business-password-reset", "stale-reset-setup"])
def test_reset_link_forwards_phase_and_pretrigger_uids(checks, monkeypatch, phase):
    page = SimpleNamespace(text='<form><input name="reset[email]">'
                           '<input name="reset[_token]" value="synthetic"></form>')
    form = SimpleNamespace(select_one=lambda _: {"value": "synthetic-csrf"},
                           select=lambda _: [{"name": "reset[email]"}])
    monkeypatch.setattr(checks, "get", lambda *args: page)
    monkeypatch.setattr(checks, "dom", lambda response: response.text)
    monkeypatch.setattr(checks, "find_form", lambda *args: form)
    monkeypatch.setattr(checks, "submit", Mock(return_value=SimpleNamespace(status_code=200)))
    capture = Mock(return_value={"receipt": "synthetic.json"})
    monkeypatch.setattr(checks, "new_mail", capture)
    before = {"1", "3"}
    assert checks.reset_link(object(), "member@mail.test", before, phase=phase) == capture.return_value
    capture.assert_called_once_with("member@mail.test", before, "/forgotten-password/", phase=phase)


def test_real_call_sites_label_used_reset_and_stale_setup_separately():
    tree = ast.parse((SCENE / "inputs/check.py").read_text())
    business = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "business")
    reset_phases = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"new_mail", "reset_link"}:
            assert any(keyword.arg == "phase" for keyword in node.keywords), ast.unparse(node)
    for node in ast.walk(business):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "reset_link":
            reset_phases.append(next(keyword.value.value for keyword in node.keywords if keyword.arg == "phase"))
    assert reset_phases == ["business-password-reset", "stale-reset-setup"]
    save_call = next(node for node in ast.walk(business) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name) and node.func.id == "save")
    fields = {key.value: ast.unparse(value) for key, value in zip(save_call.args[1].keys, save_call.args[1].values)}
    assert fields["password_reset_mail_receipt"] == "recovery['receipt']"
    assert fields["stale_reset_mail_receipt"] == "stale_reset['receipt']"
