"""Runner checks use synthetic scripts, never Docker or real business commands."""

from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from run_all import run_all


def scenario(root: Path, name: str, *, test_code=0, reset_failure=None):
    path = root / "mock-package" / name
    path.mkdir(parents=True)
    event_file = root / "events.txt"
    record = f"from pathlib import Path\nwith Path({str(event_file)!r}).open('a') as log:\n    log.write({name!r} + '.%s\\n')\n"
    (path / "test.py").write_text(
        record % "test" + f"print('人工输出：{name} 的模拟测试', flush=True)\n"
        "Path('artifact.txt').write_text('owned by this scenario')\n"
        f"raise SystemExit({test_code})\n", encoding="utf-8",
    )
    failure = {"before": "not artifact.exists()", "after": "artifact.exists()"}.get(reset_failure, "False")
    (path / "reset.py").write_text(
        record % "reset" + "artifact = Path('artifact.txt')\n"
        f"if {failure}:\n    raise SystemExit(17)\n"
        "artifact.unlink(missing_ok=True)\n", encoding="utf-8",
    )
    return path


def events(root: Path):
    return (root / "events.txt").read_text(encoding="utf-8").splitlines()


def check_success(root: Path):
    second = scenario(root, "b")
    first = scenario(root, "a")
    decoy = first / "output" / "test.py"
    decoy.parent.mkdir()
    decoy.write_text("raise SystemExit('must not discover generated files')\n")
    (first / "test_extra.py").write_text("raise SystemExit('must not discover pytest tests')\n")
    assert run_all(root) == 0
    assert events(root) == ["a.reset", "a.test", "a.reset", "b.reset", "b.test", "b.reset"]
    assert not any(path.joinpath("artifact.txt").exists() for path in (first, second))


def check_test_failure(root: Path):
    first = scenario(root, "a", test_code=9)
    scenario(root, "b")
    assert run_all(root) == 1
    assert events(root) == ["a.reset", "a.test", "a.reset", "b.reset", "b.test", "b.reset"]
    assert not (first / "artifact.txt").exists()


def check_missing_reset(root: Path):
    scenario(root, "a")
    scenario(root, "b").joinpath("reset.py").unlink()
    assert run_all(root) == 2
    assert not (root / "events.txt").exists()


def check_cleanup_failure(root: Path):
    scenario(root, "a", reset_failure="after")
    scenario(root, "b")
    assert run_all(root) == 1
    assert events(root) == ["a.reset", "a.test", "a.reset"]


def check_prepare_failure(root: Path):
    scenario(root, "a", reset_failure="before")
    scenario(root, "b")
    assert run_all(root) == 1
    assert events(root) == ["a.reset"]


CASES = [
    ("success", "按路径顺序，每个模拟测试一次，前后复位；跳过产物与 pytest 脚本", check_success),
    ("test-failure", "预期测试返回 9；仍清理并继续后续场景，总入口返回 1", check_test_failure),
    ("missing-reset", "预期缺少 reset 时返回 2，任何脚本均未启动", check_missing_reset),
    ("cleanup-failure", "预期末次 reset 返回 17；停止后续场景，总入口返回 1", check_cleanup_failure),
    ("prepare-failure", "预期准备 reset 返回 17；本场景和后续测试均未启动", check_prepare_failure),
]
