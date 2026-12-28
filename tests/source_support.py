"""Verify complete, identical read-only source trees in both consumers."""

import hashlib
import json
import os
from pathlib import Path


CHECK = '''import errno
import hashlib
import json
import os
from pathlib import Path

root = Path('/source')
expected = json.loads(Path('/tmp/wcs-source-manifest.json').read_text())
actual = {}
for path in sorted(root.rglob('*')):
    relative = path.relative_to(root).as_posix()
    if path.is_symlink():
        actual[relative] = ['symlink', os.readlink(path)]
    elif path.is_dir():
        actual[relative] = ['directory']
    else:
        actual[relative] = ['file', hashlib.sha256(path.read_bytes()).hexdigest()]
assert actual == expected, 'Mounted source differs from the complete host src tree'
assert root.resolve() == root
assert os.statvfs(root).f_flag & os.ST_RDONLY
marker = root / '.wcs-source-write-check'
try:
    with marker.open('xb'):
        pass
except OSError as error:
    assert error.errno == errno.EROFS, error
else:
    marker.unlink()
    raise AssertionError('Source mount unexpectedly accepted a write')
print(json.dumps({'project_root': str(root), 'entries_verified': len(actual), 'read_only': True, 'complete_host_source': True}))
'''


def verify_source(scene, experiment, execute, exp, analysis_service, *, label="source"):
    scene = Path(scene)
    site = scene.name.removeprefix("website-")
    source = scene.parents[2] / "docker/websites" / site / "src"
    work = scene / "output/run"
    manifest = {}
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source).as_posix()
        if path.is_symlink():
            # os.readlink keeps the target text verbatim (including a trailing
            # slash on directory symlinks), which is what the in-container
            # check below also reads; Path.readlink() would drop the slash and
            # report a false mismatch for such links.
            manifest[relative] = ["symlink", os.readlink(path)]
        elif path.is_dir():
            manifest[relative] = ["directory"]
        else:
            manifest[relative] = ["file", hashlib.sha256(path.read_bytes()).hexdigest()]
    inputs = {
        "wcs-source-check.py": CHECK,
        "wcs-source-manifest.json": json.dumps(manifest, indent=2),
    }
    for name, text in inputs.items():
        (work / name).write_text(text)
    print(
        f"[测试] {site} 完整 src 的 {len(manifest)} 项文件/目录在 ground 与 Serena 中均位于 /source，内容一致且写入被拒绝。",
        flush=True,
    )
    for role, selector, python in (
        ("ground", "ground/ground", "python3"),
        ("serena", analysis_service, "/opt/serena/bin/python"),
    ):
        for name in inputs:
            exp(
                ["copy", "in", str(experiment), selector, str(work / name), f"/tmp/{name}"],
                f"{label}-{role}-copy-{name}",
            )
        execute(selector, [python, "/tmp/wcs-source-check.py"], f"{label}-{role}-verify")
