import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("runner_checks", Path(__file__).with_name("checks.py"))
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


@pytest.mark.parametrize("name,description,check", checks.CASES, ids=[case[0] for case in checks.CASES])
def test_runner(name, description, check, tmp_path):
    check(tmp_path / name)
