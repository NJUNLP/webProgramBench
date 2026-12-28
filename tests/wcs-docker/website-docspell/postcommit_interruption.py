#!/usr/bin/env python3
"""Actual retained-container exporter interruption regression (no lifecycle changes).

Run under output/supervisor/focused.lock. First install the rebuilt, hash-checked
export.sh into the retained target; the script refuses mismatched runtime bytes.
Exports use dedicated container-local publication directories, not live /exports.
All native route/schema generation and validation still run unchanged.
"""
import hashlib
import json
from pathlib import Path
import subprocess

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
OUT = SCENE / "output/postcommit-interruption"
PROJECT = "wcs-0ffc9ed57cf1beff-website"
STAGE = "/var/lib/wcs-postcommit-regression"
PUBLIC = "/var/lib/wcs-postcommit-regression-public"
VERIFY = r'''
import hashlib, json, pathlib, sys
p = pathlib.Path(sys.argv[1])
assert p.is_dir(), 'publication pointer is dangling'
b = json.loads((p/'bundle.json').read_text())
assert len(b['files']) == 11, b
for name, meta in b['files'].items():
    data = (p/name).read_bytes()
    assert len(data) == meta['bytes'], name
    assert hashlib.sha256(data).hexdigest() == meta['sha256'], name
for name in ('initial_rsg.json','initial_variables.json','provided_resource_values.json'):
    assert (p/name).read_bytes() == b'', name
assert p.resolve().name == b['batch'], (str(p.resolve()), b['batch'])
print(json.dumps({'batch':b['batch'], 'resolved':str(p.resolve()),
 'hashes':{f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in p.iterdir() if f.is_file()},
 'receipt_files':len(b['files']), 'coherent':True}))
'''


def command(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=180)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    found = command(["docker", "ps", "-q", "--filter", "label=com.docker.compose.project=" + PROJECT,
                     "--filter", "label=com.docker.compose.service=target"])
    assert found.returncode == 0, found.stderr
    ids = found.stdout.split()
    assert len(ids) == 1, ids
    target = ids[0]
    source = REPO / "docker/websites/docspell/scripts/export.sh"
    expected = hashlib.sha256(source.read_bytes()).hexdigest()
    actual = command(["docker", "exec", target, "sha256sum", "/opt/wcs/export.sh"])
    assert actual.returncode == 0 and actual.stdout.split()[0] == expected, actual
    results = {"container": target, "project": PROJECT, "runtime_script_sha256": expected,
               "stage_root": STAGE, "public_root": PUBLIC, "cases": []}

    def snapshot(public=PUBLIC):
        reply = command(["docker", "exec", target, "python3", "-c", VERIFY, public])
        assert reply.returncode == 0, reply.stderr
        return json.loads(reply.stdout)

    def export(label, variable=None, value="1", success=False):
        argv = ["docker", "exec", "-e", "WCS_EXPORT_STAGE_ROOT=" + STAGE,
                "-e", "WCS_EXPORT_DIR=" + PUBLIC]
        if variable:
            argv += ["-e", variable + "=" + value]
        reply = command(argv + [target, "sh", "/opt/wcs/export.sh"])
        (OUT / (label + ".stdout")).write_text(reply.stdout)
        (OUT / (label + ".stderr")).write_text(reply.stderr)
        assert (reply.returncode == 0) == success, (label, reply.returncode, reply.stderr)
        after = snapshot()
        item = {"case": label, "exit_code": reply.returncode, "bundle": after}
        results["cases"].append(item)
        print(json.dumps({"case": label, "exit_code": reply.returncode,
                          "readable_coherent_batch": after["batch"]}), flush=True)
        return after

    live_before = snapshot("/exports")
    old = export("baseline", success=True)
    for variable, label in (("WCS_EXPORT_FAIL_AFTER_ROUTES", "precommit-after-routes"),
                            ("WCS_EXPORT_FAIL_BEFORE_PUBLISH", "precommit-before-publish"),
                            ("WCS_EXPORT_FAIL_DURING_PUBLISH", "precommit-before-replace")):
        after = export(label, variable)
        assert after == old, (label, "precommit failure changed the active batch")

    for signal in ("TERM", "HUP"):
        after = export("postcommit-" + signal.lower(),
                       "WCS_EXPORT_INTERRUPT_AFTER_PUBLISH", signal)
        expected_exit = {"TERM": 143, "HUP": 129}[signal]
        assert results["cases"][-1]["exit_code"] == expected_exit
        assert after["batch"] != old["batch"], "injection must run after replacement"
        stderr = (OUT / ("postcommit-" + signal.lower() + ".stderr")).read_text()
        assert "injected post-replacement interruption: " + signal in stderr
        results["cases"][-1]["post_replacement_confirmed"] = True
        old = after
        retry = export("retry-after-" + signal.lower(), success=True)
        assert retry["batch"] != old["batch"]
        old = retry

    live_after = snapshot("/exports")
    assert live_after == live_before, "isolated regression changed live /exports"
    results["live_exports_before"] = live_before
    results["live_exports_after"] = live_after
    results.update(passed=True, precommit_old_hashes_preserved=True,
                   deferred_postcommit_signals_preserve_complete_new_batch=True,
                   retry_after_each_interruption=True, live_exports_untouched=True)
    (OUT / "verification.json").write_text(json.dumps(results, indent=2) + "\n")
    print("[PASS] pointer-aware cleanup: 3 precommit failures, 2 postcommit signals, 2 retries", flush=True)


if __name__ == "__main__":
    main()
