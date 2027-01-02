from wcs_baseboard.evidence import encode, digest
from wcs_judge_scoring.lib_evaluation import aggregate_node_entries, evaluate_run


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(data))


def example(work, site="demo", imported=False, startup=False):
    run = "eval-" + site
    task = work / "workspace/tasks/example"
    folder = task / "output/evaluations" / run
    image = {"value": f"wcs/infer-result/{site}/candidate:latest", "image_id": "sha256:" + "a"*64,
             "model": None if imported else "example", "harness": None if imported else "test-agent"}
    base = {"website": site, "run_id": run, "target": "infer", "image": image}
    spec = {"role": "group-1", "identity": "publication-id", "experiment": "source"}
    save(folder / "plan.json", {**base, "groups": [spec], "runner": {"value": "example-bundle"}})
    experiment = work / "workspace" / site / "judge"
    root = experiment / "workspace/evaluations/selected"
    output = root / "output"
    check = {"source_status": "passed", "role": "setup",
             "ui": [{"index": 0, "status": "passed"}], "network": [], "database": [],
             "rewards": {key: {"status": "passed", "reward": 1, "total": int(key == "ui")}
                         for key in ("ui", "network", "database")}}
    checklist = {"schema_version": 2, "nodes": {"E000001": check, "E000002": dict(check, role="test")}}
    save(root / "package/checklist.json", checklist)
    save(root / "package/source.json", {"private": True})
    save(root / "package/context.json", {"url": "http://website.test/"})
    save(root / "package/publication.json", {"identity": spec["identity"], "files": {
        f.name: digest(f) for f in (root / "package").iterdir()}})
    save(root / "config.yaml", {"database": {"password": "example-only"}})
    save(experiment / "mail.compose.yaml", {"services": {"mail": {}}})
    save(experiment / "workspace/.config/opencode/opencode.json", {"excluded": "runner-home"})
    save(root.parent / ".session.lock", {"excluded": "session-lock"})
    save(root / "package/__pycache__/compiled.pyc", {"excluded": "bytecode"})
    save(output / "workspace/__pycache__/compiled.pyc", {"excluded": "bytecode"})
    save(root.parent / "wrong-attempt/result.json", {"state": "failed"})
    if not startup:
        node = output / "nodes/E000001"
        save(node / "testsuite_result.json", {"status": "passed", "ui": {"steps": [{"step": 1, "status": "passed"}]}})
        save(node / "authentication/agent/opencode.events.jsonl", {"event": "login"})
        save(node / "agent/human.log", {"event": "test"})
        save(node / "opencode.json", {"mcp": {}})
        save(node / ".opencode/agents/executor.md", {"prompt": "executor"})
        save(output / "workspace/source.json", {"private": True})
        save(output / "workspace/context.json", {"url": "http://website.test:18000/",
                                                "project": {"base_url": "http://website.test:18000"}})
        (output / "workspace/empty").mkdir()
        (output / "workspace/duplicate").write_bytes(b"example")
        (node / "symlink").symlink_to(root / "config.yaml")
        (node / "screenshot.png").write_bytes(b"example")
    score = evaluate_run(checklist, output)
    save(output / "score.json", score)
    status = {"state": "completed", "publication": spec["identity"]}
    result = {**status, "model": "example/judge", "image_id": image["image_id"],
              "flow_run_id": "selected-branch", "score": score}
    if startup:
        result.update(reason="candidate_start_failed", startup_log=str(root / "startup.log"))
        (root / "startup.log").write_text("failed probe")
    save(root / "result.json", result)
    row = {**spec, **status, "directory": str(experiment), "result": str(root / "result.json")}
    save(folder / "result.json", {**base, "state": "completed", "groups": [row], "score_scope": "all_nodes",
                                  "score": aggregate_node_entries(list(score["per_node"].values()))})
    for branch in ("selected-branch", "other"):
        command = task / "logs/exec" / branch
        save(command / "attempt.json", {"workflow": {"flow_run_id": branch}})
        (command / "stdout.log").write_text(branch)
    save(work / f"{site}.json", {image["value"]: "ghcr.io/example/demo@sha256:" + "b"*64})
    return folder
