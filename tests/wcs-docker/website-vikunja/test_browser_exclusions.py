"""Pure regression checks; no Ground dependencies or browser mutations."""
import ast
import fnmatch
import json
from pathlib import Path
from urllib.parse import urlparse

import pytest

SCENE = Path(__file__).resolve().parent
RULES = json.loads((SCENE.parents[2] / "docker/websites/vikunja/scripts/endpoint-exclusions.json").read_text())
# Load the actual pure helper without importing Ground-only website_checks.
TREE = ast.parse((SCENE / "inputs/check.py").read_text())
FUNCTION = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "matches_excluded_api")
NAMESPACE = {"fnmatch": fnmatch, "urlparse": urlparse}
exec(compile(ast.Module(body=[FUNCTION], type_ignores=[]), "check.py", "exec"), NAMESPACE)
match = NAMESPACE["matches_excluded_api"]


@pytest.mark.parametrize("rule", RULES, ids=lambda rule: rule["path"])
def test_all_authoritative_rules(rule):
    url = "http://website.test" + rule["path"].replace("*", "123") + "?page=1"
    assert match(rule.get("methods", ["GET"])[0], url, RULES)


@pytest.mark.parametrize("scope", ["tasks", "projects"])
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_scoped_time_entries(scope, method):
    assert match(method, f"http://website.test/api/v2/{scope}/42/time-entries?x=1", RULES)
    assert not match(method, f"http://website.test/api/v2/{scope}/42", RULES)


def test_method_specific_rule():
    url = "http://website.test/api/v2/invite-links/check"
    assert match("POST", url, RULES)
    assert match("post", url, RULES)
    assert not match("GET", url, RULES)
    assert not match("OPTIONS", url, RULES)


@pytest.mark.parametrize("path", ["/api/v2/projects/42/tasks", "/api/v2/tasks/42/attachments", "/api/v2/user", "/api/v2/labels", "/api/v2/login"])
def test_retained_business_paths(path):
    assert not match("GET", "http://website.test" + path, RULES)


def test_query_is_not_a_route():
    assert not match("GET", "http://website.test/api/v2/tasks?next=/api/v2/time-entries", RULES)


BROWSER = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "browser")


def actual_assignment(name, namespace):
    """Execute the real browser consumer, not a reimplementation of it."""
    assignment = next(n for n in ast.walk(BROWSER) if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == name for t in n.targets))
    exec(compile(ast.Module(body=[assignment], type_ignores=[]), "check.py", "exec"), namespace)
    return namespace[name]


def actual_absence_assertion(name, namespace):
    assertion = next(n for n in ast.walk(BROWSER) if isinstance(n, ast.Assert)
                     and isinstance(n.test, ast.UnaryOp) and isinstance(n.test.op, ast.Not)
                     and isinstance(n.test.operand, ast.Name) and n.test.operand.id == name)
    exec(compile(ast.Module(body=[assertion], type_ignores=[]), "check.py", "exec"), namespace)


def summary_namespace(requests):
    return {**NAMESPACE, "all_requests": requests, "exclusion_rules": RULES,
            "network_evidence": {}, "evidence": {}, "errors": [], "json": json}


def test_actual_invite_summary_accepts_ordinary_request_tuples():
    ns = summary_namespace([("GET", "http://website.test/api/v2/info")])
    assert actual_assignment("invite_requests", ns) == []
    actual_absence_assertion("invite_requests", ns)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_actual_invite_summary_rejects_requests_regardless_of_response(method):
    url = "http://website.test/api/v2/invite-links/check?token=synthetic"
    ns = summary_namespace([("GET", "http://website.test/api/v2/info"), (method, url)])
    assert actual_assignment("invite_requests", ns) == [url]
    with pytest.raises(AssertionError):
        actual_absence_assertion("invite_requests", ns)


def test_actual_network_and_result_summaries_serialize_tuples():
    url = "http://website.test/api/v2/projects"
    ns = summary_namespace([("POST", url), ("GET", url), ("GET", url)])
    assert actual_assignment("excluded_paths", ns) == []
    actual_absence_assertion("excluded_paths", ns)
    # Evaluate the production JSON serialization expression used by write_text.
    serialization = next(n for n in ast.walk(BROWSER) if isinstance(n, ast.Call)
                         and isinstance(n.func, ast.Attribute) and n.func.attr == "dumps"
                         and n.args and isinstance(n.args[0], ast.Dict)
                         and any(isinstance(k, ast.Constant) and k.value == "request_methods"
                                 for k in n.args[0].keys))
    network = json.loads(eval(compile(ast.Expression(serialization), "check.py", "eval"), ns))
    assert network == {"routes": {}, "requests": [url], "errors": 0,
                       "request_methods": [{"method": "GET", "url": url}, {"method": "POST", "url": url}]}
    result = next(n.args[1] for n in ast.walk(BROWSER) if isinstance(n, ast.Call)
                  and isinstance(n.func, ast.Name) and n.func.id == "save"
                  and isinstance(n.args[0], ast.Constant) and n.args[0].value == "browser")
    summary = eval(compile(ast.Expression(result), "check.py", "eval"), ns)
    assert summary["excluded_api_absence_verified"] is True
    assert summary["excluded_api_requests_observed"] == []
    assert summary["excluded_api_rules"] == RULES
    json.dumps(summary)


@pytest.mark.parametrize("path", ["/api/v2/tasks/42/time-entries", "/api/v2/projects/42/time-entries", "/api/v2/invite-links/check"])
def test_actual_final_summary_rejects_excluded_request_tuples(path):
    ns = summary_namespace([("POST", "http://website.test" + path)])
    assert actual_assignment("excluded_paths", ns) == [("POST", path)]
    with pytest.raises(AssertionError):
        actual_absence_assertion("excluded_paths", ns)
