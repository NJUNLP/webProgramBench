#!/usr/bin/env python3
"""One invocation per command; the second configuration tests idempotence."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import time

from support import SCENE, REPO, setup, container_file, wait_terminal, wait_metadata_history
from workspace_support import cli, describe
from wcs_exp.prefect_config import client


def verify_observations(settings):
    from prefect.results import ResultRecord
    from prefect.serializers import PickleSerializer

    with client(settings) as api:
        records = [*api.read_flow_runs(), *api.read_task_runs()]
        assert all("test-only-" not in record.model_dump_json() for record in records)
    storage = Path(settings.require("PREFECT_HOME")) / "storage"
    results = [path for path in storage.rglob("*") if path.is_file()]
    for path in results:
        record = ResultRecord.deserialize(path.read_bytes(), backup_serializer=PickleSerializer())
        assert "test-only-" not in json.dumps(record.result, default=str)
    print(f"[凭据检查] {len(records)} 条 Prefect 记录、{len(results)} 份持久结果均无测试 key。", flush=True)


def exercise(work):
    describe(SCENE, "真实 OpenCode：多 provider、同一 API 模型的双参数别名、chat/responses、全局 MCP 执行时限、元数据 override、幂等与 key 轮换；本地模拟接口验证请求，不调用付费模型。")
    directory, settings = setup(work)
    catalog_file = work / "inputs/catalog.json"
    arrived, release = Event(), Event()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            arrived.set()
            release.wait()
            if (work / "catalog-error").exists():
                self.send_response(503)
                self.end_headers()
                return
            payload = catalog_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)
        def log_message(self, *_): pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    (directory / "logs").mkdir(exist_ok=True)
    (directory / "logs/catalog-url.txt").write_text(f"http://127.0.0.1:{server.server_port}/models")
    entry = str(SCENE / "inputs/flows.py") + ":configure_fixture"
    params = work / "target.json"
    params.write_text(json.dumps({"service": "ground/ground"}))

    def command(arguments, label, expected=0):
        return cli(SCENE, "wcs_exp", arguments, label, expected, cwd=work)

    def configure(label, expected=0):
        return command(["workflow", "run", entry, str(directory), "--params", str(params)], label, expected)

    def config_bytes():
        return container_file(directory, settings, "/workspace/.config/opencode/opencode.json")

    def credentials():
        providers = json.loads(config_bytes())["providers"]
        return {
            name: container_file(directory, settings, providers[name]["settings"]["apiKey"][6:-1])
            for name in ("gateway-a", "gateway-b")
        }

    try:
        print("[普通用户] 检查服务与宿主调用者 UID/GID 一致，配置及私有 key 由该用户生成。", flush=True)
        identity = command(["exec", str(directory), "ground/ground", "--", "python3", "-c",
            "import os,json; print(json.dumps({'uid':os.getuid(),'gid':os.getgid()}))"], "execution-user")["data"]
        assert json.loads(Path(identity["stdout"]).read_text()) == {"uid": os.getuid(), "gid": os.getgid()}
        command(["exec", str(directory), "ground/ground", "--", "mkdir", "-p", "/workspace/.config/opencode"], "prepare-user-config")
        command(["copy", "in", str(directory), "ground/ground", str(SCENE / "inputs/user-opencode.json"), "/workspace/.config/opencode/opencode.json"], "existing-user-config")
        detached = command(["workflow", "run", entry, str(directory), "--params", str(params), "-d"], "configure-detached")["data"]
        while not arrived.wait(0.1):
            if wait_state(detached["run_id"], settings).is_final():
                raise AssertionError("Workflow ended before requesting metadata")
        wait_metadata_history(detached["run_id"], settings)
        output = SCENE / "output"
        event_file = output / "live.events.jsonl"
        with (output / "live.stdout").open("w") as log:
            observer = subprocess.Popen([sys.executable, "-m", "wcs_exp", "workflow", "events", detached["run_id"], "--follow", "-o", "human", "-o", f"json={output / 'live.json'}", "-o", f"event={event_file}"], cwd=work, stdout=log, stderr=subprocess.STDOUT)
            while "Fetching OpenRouter" not in (event_file.read_text() if event_file.exists() else ""):
                if observer.poll() is not None:
                    raise AssertionError("Observer ended before the live metadata stage")
                time.sleep(0.1)
            assert not wait_state(detached["run_id"], settings).is_final()
            print("[实时事件] 元数据请求尚未返回时，CLI 已收到配置阶段日志。", flush=True)
            release.set()
            assert observer.wait() == 0
        print((output / "live.stdout").read_text(), flush=True)
        observed = json.loads((output / "live.json").read_text())
        records = [json.loads(line) for line in event_file.read_text().splitlines()]
        assert observed["status"] == "ok"
        assert records[-1]["data"] == {"exit_code": 0, "result": observed}
        assert wait_terminal(detached["run_id"], settings).is_completed()
        first = config_bytes()
        assert json.loads(first)["mcp"]["timeout"]["execution"] == 300_000
        second = configure("configure-repeat")
        assert second["data"]["state_type"] == "COMPLETED"
        assert config_bytes() == first and len(requests) == 2
        command(["exec", str(directory), "ground/ground", "--", "python3", "-c",
            "from pathlib import Path; import os; paths=[Path('/workspace/.config/opencode/opencode.json'), *Path('/tmp/wcs-opencode-keys').glob('*.key')]; assert len(paths)==3; assert all(p.stat().st_uid==os.getuid() and p.stat().st_mode & 0o777==0o600 for p in paths); print('Global config and keys: service UID, mode 0600')"], "private-file-ownership")["data"]
        providers = json.loads(first)["providers"]
        assert set(providers) == {"gateway-a", "gateway-b", "unrelated"}
        assert 'not-selected' not in providers['gateway-a']['models']
        assert 'unused-gateway' not in providers
        assert providers["gateway-a"]["name"] == "Keep this provider name"
        assert providers["gateway-a"]["models"]["internal-model"]["settings"] == {"reasoningEffort": "low"}
        assert providers["gateway-b"]["package"] == "@opencode/ai/providers/openai-compatible/responses"
        assert providers["gateway-a"]["models"]["internal-model"]["limit"]["context"] == 16000
        # Load through native OpenCode, retaining only safe projections.
        command(["copy", "in", str(directory), "ground/ground", str(REPO / "workflows/llm/apply_opencode.py"), "/tmp/inspect-providers.py"], "inspect-helper")
        print("[多工作区] 在 /workspace/tasks/refine 和 /tmp 下分别启动 OpenCode，provider 与 MCP 必须来自同一全局配置。", flush=True)
        for index, cwd in enumerate(("/workspace/tasks/refine", "/tmp/wcs-provider-independent")):
            inspected = command(["exec", str(directory), "ground/ground", "--", "python3", "-c",
                "import os,runpy,sys; from pathlib import Path; Path(sys.argv[1]).mkdir(parents=True,exist_ok=True); os.chdir(sys.argv[1]); sys.argv=['/tmp/inspect-providers.py','inspect']; runpy.run_path(sys.argv[0],run_name='__main__')",
                cwd], f"native-inspect-{index}")["data"]
            native = json.loads(Path(inspected["stdout"]).read_text())
            assert [doc["path"] for doc in native["documents"]] == ["/workspace/.config/opencode/opencode.json"]
            user = native["documents"][0]
            assert user["model"] == {"providerID": "global", "model": "keep"}
            assert user["agents"]["title"]["model"] == {"providerID": "preserved", "model": "small"}
            assert "fixture" in user["mcp"]
            assert set(native["providers"]) == {"gateway-a", "gateway-b", "unrelated"}
        assert native["providers"]["gateway-a"]["package"] == "@opencode/ai/providers/openai-compatible"
        assert native["providers"]["gateway-b"]["package"] == "@opencode/ai/providers/openai-compatible/responses"
        # V2 uses reasoning declarations to derive variants; its runtime model
        # response exposes effective tools/media/temperature capabilities.
        user = next(doc for doc in native["documents"] if doc["path"] == "/workspace/.config/opencode/opencode.json")
        assert user["declared_capabilities"]["gateway-a"]["internal-model"]["reasoning"]["supported"]
        assert native["providers"]["gateway-a"]["models"]["internal-model"]["capabilities"]["tools"]
        for alias in ("deepseek-think", "deepseek-direct"):
            assert native["providers"]["gateway-a"]["models"][alias]["modelID"] == "internal-deepseek"
        assert all(native["providers"][name]["key_configured"] for name in ("gateway-a", "gateway-b"))
        print("[双模型预设] 选择两个不同模型名，向容器内模拟 API 发出请求，确认实际 slug 相同、temperature/thinking 独立。", flush=True)
        command(["copy", "in", str(directory), "ground/ground", str(SCENE / "inputs/probe_presets.py"), "/tmp/probe-presets.py"], "preset-probe-input")
        probed = command(["exec", str(directory), "ground/ground", "--", "python3", "/tmp/probe-presets.py"], "native-preset-requests")["data"]
        preset_requests = [json.loads(line) for line in Path(probed["stdout"]).read_text().splitlines()]
        assert [item["alias"] for item in preset_requests] == ["gateway-a/deepseek-think", "gateway-a/deepseek-direct"]
        # Optional per-project JSONC remains a native feature, but none of the
        # framework's provider/MCP settings depend on discovering such a file.
        command(["exec", str(directory), "ground/ground", "--", "mkdir", "-p", "/workspace/tasks/custom"], "prepare-jsonc-case")
        command(["copy", "in", str(directory), "ground/ground", str(SCENE / "inputs/project-opencode.jsonc"), "/workspace/tasks/custom/opencode.jsonc"], "optional-project-jsonc")
        inspected = command(["exec", str(directory), "ground/ground", "--", "sh", "-c", "cd /workspace/tasks/custom && python3 /tmp/inspect-providers.py inspect"], "native-jsonc-inspect")["data"]
        project = next(doc for doc in json.loads(Path(inspected["stdout"]).read_text())["documents"]
                       if doc["path"] == "/workspace/tasks/custom/opencode.jsonc")
        assert project["model"] == {"providerID": "preserved", "model": "selected"}
        listed = command(["exec", str(directory), "ground/ground", "--", "opencode", "models", "--standalone"], "native-models")["data"]
        model_list = Path(listed["stdout"]).read_text()
        assert "gateway-a/internal-model" in model_list and "gateway-b/response-model" in model_list
        assert "gateway-a/deepseek-think" in model_list and "gateway-a/deepseek-direct" in model_list
        env = work / ".env"
        env.write_text(env.read_text().replace("test-only-gateway-a-sentinel", "test-only-rotated-sentinel"))
        assert configure("configure-key-rotation")["data"]["state_type"] == "COMPLETED"
        assert config_bytes() == first
        rotated = credentials()
        assert rotated == {"gateway-a": b"test-only-rotated-sentinel", "gateway-b": b"test-only-gateway-b-sentinel"}
        # A missing slug is a preparation failure and must preserve both files.
        catalog = json.loads(catalog_file.read_text())
        catalog_file.write_text('{"data": []}')
        assert configure("configure-missing-slug", 1)["data"]["state_type"] == "FAILED"
        assert config_bytes() == first and credentials() == rotated
        catalog_file.write_text(json.dumps(catalog))
        (work / "catalog-error").touch()
        assert configure("configure-network-failure", 1)["data"]["state_type"] == "FAILED"
        assert config_bytes() == first and credentials() == rotated
        (work / "catalog-error").unlink()
        content = env.read_text()
        env.write_text(content.replace("TEST_GATEWAY_A_KEY=test-only-rotated-sentinel", ""))
        assert configure("configure-missing-key", 1)["data"]["state_type"] == "FAILED"
        assert config_bytes() == first and credentials() == rotated
        env.write_text(content)
        command(["stop", str(directory)], "stop-before-recreation")
        subprocess.run(["docker", "compose", "-f", str(directory / "ground.compose.yaml"), "down", "--volumes"], check=True, capture_output=True)
        command(["up", str(directory)], "recreate-environment")
        assert configure("configure-recreated")["data"]["state_type"] == "COMPLETED"
        assert config_bytes() == first and credentials() == rotated
        before = command(["status", str(directory)], "resident-status")["data"]
        assert all(s["state"] == "running" for p in before["projects"] for s in p["services"])
        assert all(key not in config_bytes() for key in (b"test-only-gateway-a-sentinel", b"test-only-gateway-b-sentinel", b"test-only-rotated-sentinel"))
        for path in output.rglob("*"):
            # Container user files retain their native ownership/mode; WCS
            # public observations, not private application data, are scanned.
            if path.is_relative_to(directory / "data"):
                continue
            if path.is_file() and path.suffix in (".json", ".jsonl", ".log", ".stdout", ".stderr"):
                content = path.read_bytes()
                assert b"test-only-gateway-a-sentinel" not in content
                assert b"test-only-gateway-b-sentinel" not in content
                assert b"test-only-rotated-sentinel" not in content
        assert not any((directory / "logs/workflow-tmp").iterdir())
        verify_observations(settings)
        (output / "verification.json").write_text(json.dumps({"passed": True, "directory": str(directory), "metadata_requests": len(requests), "native_configuration": native, "preset_requests": preset_requests}, indent=2))
        print(f"[现场保留] {directory}\n[清理入口] uv run {SCENE / 'reset.py'}", flush=True)
        return directory
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def wait_state(run_id, settings):
    from uuid import UUID
    with client(settings) as api:
        return api.read_flow_run(UUID(str(run_id))).state


if __name__ == "__main__":
    exercise(SCENE / "output/manual")
