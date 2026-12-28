"""Kolibri scene mechanics; artifacts and resources belong to this workspace.

The shared :class:`tests.website_scene.WebsiteScene` helper keeps defaults for
the older scenes.  This module declares Kolibri's choices explicitly instead
of silently inheriting them:

* build services ``target`` and ``serena`` from ``compose.build.yaml``;
* dependency image ``postgres:16-bookworm`` (Kolibri has no Redis/Celery);
* export selector ``website/target``, discovered from the
  ``io.webclonesuite.export-inputs`` label by the default workflow;
* database ``website``/``website`` on PostgreSQL 16;
* resource pool in the shared scene profile (``10.236.0.0/16``,
  host ports ``58000-58999``, ``/28`` subnets);
* business capabilities: startup-provisioned facility and administrator,
  native classroom/user/role APIs, native self-signup, no mail subsystem.

The export acceptance also starts a scene-owned Prefect server and process
worker so the production workflow (``workflows/testsuite/export.py:run``) is
executed once with its default parameters rather than a direct ``exec``.
"""

import fnmatch
import hashlib
import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import psutil
from wcs_cli import load_settings
from wcs_exp import prefect_server
from wcs_exp.prefect_config import client as prefect_client
from wcs_exp.prefect_config import prefect_context, subprocess_environment
from website_scene import WebsiteScene

from prefect.client.schemas.actions import WorkPoolCreate
from prefect.exceptions import ObjectNotFound
from prefect.workers.process import ProcessWorker

SITE = "kolibri"
EXPORT_FILES = {
    "endpoints.json",
    "endpoints.raw.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
}
REQUIRED_SCHEMA_TABLES = {
    "django_migrations",
    "kolibriauth_collection",
    "kolibriauth_facilitydataset",
    "kolibriauth_facilityuser",
    "kolibriauth_role",
    "device_devicesettings",
    "device_devicepermissions",
    "content_channelmetadata",
}
REQUIRED_ENDPOINTS = {
    ("/en/auth/", "GET"),
    ("/en/device/", "GET"),
    ("/en/facility/", "GET"),
    ("/en/learn/", "GET"),
    ("/en/profile/", "GET"),
    ("/api/auth/session/", "POST"),
    ("/api/auth/facility/", "GET"),
    ("/api/auth/classroom/", "GET"),
    ("/api/auth/facilityuser/", "GET"),
    ("/api/auth/role/", "GET"),
    ("/api/auth/signup/", "POST"),
}
PREFECT_POOL = "kolibri-test"

# Read-only Kolibri Studio channels, one per attached drive (src/test_channels/drive-N).
OFFLINE_CHANNELS = {
    1: "5d53b37cc90e50128a40e293d9fadb27",
    2: "b06dd546e8ba4b44bf921862c9948ffe",
    3: "305b12ea5ea84fa18f933705c23f5ee0",
}


def _apply_rules(entries, rules):
    """Mirror docker/shared/endpoint-tools/filter.py exactly."""
    kept = []
    for entry in entries:
        row = dict(entry)
        methods = list(row["methods"])
        for rule in rules:
            if fnmatch.fnmatchcase(row["path"], rule["path"]):
                removed = {method.upper() for method in rule.get("methods", methods)}
                methods = [method for method in methods if method.upper() not in removed]
        if methods:
            row["methods"] = methods
            kept.append(row)
    return kept


def _pairs(entries):
    return {
        (entry["path"], method) for entry in entries for method in entry["methods"]
    }


class KolibriScene(WebsiteScene):
    # Explicit site declaration, consumed by the shared scene mechanics.
    BUILD_SERVICES = ("target", "serena")
    DEPENDENCY_IMAGES = ("postgres:16-bookworm",)
    EXPORT_SELECTOR = "website/target"

    CAPABILITIES = (
        "原生 provisioning 种子设施与管理员、设施用户/班级/角色 API、"
        "原生自助注册、无邮件子系统"
    )

    def banner(self):
        return (
            f"{self.site}: 镜像构建与启动、DNS/zipcontent、初始设施与管理员、"
            "班级/用户/角色与自助注册、浏览器排除项、Serena、默认导出 workflow 与"
            "失败保护、stop/up 保留、down -v 重置、双实例隔离（邮件不适用）。"
        )

    # -- lifecycle -------------------------------------------------------

    def cli(self, module, args, label, expected=0):
        if label not in ("up", "up-second", "export-workflow"):
            return super().cli(module, args, label, expected)
        import threading

        observed = {}
        stopped = threading.Event()

        # A rerun after an earlier failed attempt leaves the labels' JSON in
        # place; the watcher would then never see "events without result".
        for name in (label + ".json", label + ".events.jsonl"):
            (self.output / name).unlink(missing_ok=True)

        def watch():
            while not stopped.wait(0.1):
                events = self.output / (label + ".events.jsonl")
                result = self.output / (label + ".json")
                if events.exists() and not result.exists():
                    try:
                        rows = [
                            json.loads(line)
                            for line in events.read_text().splitlines()
                        ]
                        if any(
                            row["type"] == "wcs.command.progress" for row in rows
                        ):
                            observed.update(
                                progress_visible_before_result_file=True,
                                event_count=len(rows),
                            )
                            return
                    except (ValueError, OSError):
                        pass

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        try:
            result = super().cli(module, args, label, expected)
        finally:
            stopped.set()
            thread.join()
        assert observed, "No live progress observed before final JSON"
        (self.output / (label + "-live-observation.json")).write_text(
            json.dumps(observed, indent=2) + "\n"
        )
        return result

    def setup(self):
        super().setup()
        state = self.exp(["status", str(self.experiment)], "status")
        website = next(
            project for project in state["projects"] if project["group"] == "website"
        )
        assert {service["service"] for service in website["services"]} == {
            "target",
            "database",
        }, website
        by_service = {
            service["service"]: service for service in website["services"]
        }
        assert by_service["target"]["health"] == "healthy", by_service["target"]
        assert by_service["database"]["health"] == "healthy", by_service["database"]
        analysis = next(
            project for project in state["projects"] if project["group"] == "analysis"
        )
        assert {service["service"] for service in analysis["services"]} == {"serena"}
        assert all(
            service["state"] == "running"
            for project in state["projects"]
            for service in project["services"]
        )

        version = self.execute(
            self.EXPORT_SELECTOR, ["sh", "-c", "kolibri --version"], "target-version"
        )
        assert "0.19.5" in Path(version["stdout"]).read_text(), version
        self.check_offline_channels()
        restart = self.execute(
            self.EXPORT_SELECTOR,
            [
                "python3",
                "-c",
                "from kolibri.utils.conf import OPTIONS; "
                "print(repr(OPTIONS['Deployment']['RESTART_HOOKS']))",
            ],
            "restart-hooks-disabled",
        )
        assert "[]" in Path(restart["stdout"]).read_text(), restart
        self.execute(
            self.EXPORT_SELECTOR,
            [
                "python3",
                "-c",
                "import socket; "
                "socket.create_connection(('127.0.0.1', 8081), timeout=10).close(); "
                "print('zipcontent listening')",
            ],
            "target-zipcontent",
        )

        receipt = self.execute(
            "analysis/serena",
            ["cat", "/opt/wcs/serena-probe.json"],
            "serena-build-probe",
        )
        probe = json.loads(Path(receipt["stdout"]).read_text())
        assert probe["project_root"] == "/source"
        assert probe["data_folder"] == "/var/lib/wcs/serena"
        assert probe["indexed_files"] > 0
        assert probe["symbol"] == "useDevices", probe["symbol"]
        use_devices = (
            self.repo
            / "docker/websites/kolibri/src/kolibri/plugins/learn/frontend/composables/useDevices.js"
        )
        assert probe["source_sha256"] == hashlib.sha256(
            use_devices.read_bytes()
        ).hexdigest()
        assert any("cache" in item for item in probe["cache_files"])
        self.start_prefect()

    # -- offline content --------------------------------------------------

    def check_offline_channels(self):
        """Each attached drive is listed by the native local-import flow; nothing is imported."""
        for number, channel in OFFLINE_CHANNELS.items():
            self.execute(
                self.EXPORT_SELECTOR,
                [
                    "test", "-f",
                    f"/media/wcs-drive-{number}/KOLIBRI_DATA/content/databases/{channel}.sqlite3",
                ],
                f"offline-channel-drive-{number}",
            )
        # The listing behind "Attached drive or memory card" in the content wizard.
        listing = self.execute(
            self.EXPORT_SELECTOR,
            [
                "kolibri", "manage", "shell", "-c",
                "from kolibri.core.content.utils.channels import get_mounted_drives_with_channel_info\n"
                "for drive in get_mounted_drives_with_channel_info():\n"
                "    if drive.metadata['channels']:\n"
                "        print('WCS_DRIVE', drive.path, "
                "','.join(sorted(c['id'] for c in drive.metadata['channels'])))\n",
            ],
            "offline-channel-drives",
        )
        listed = dict(
            line.split()[1:]
            for line in Path(listing["stdout"]).read_text().splitlines()
            if line.startswith("WCS_DRIVE")
        )
        assert listed == {
            f"/media/wcs-drive-{number}": channel for number, channel in OFFLINE_CHANNELS.items()
        }, listed
        self.execute(
            "ground/ground",
            ["test", "-d", "/source/test_channels"],
            "offline-channel-ground",
        )

    # -- Prefect ---------------------------------------------------------

    def start_prefect(self):
        record = self.work / "prefect.json"
        if record.exists():
            return
        # Keep the Prefect API out of the shared scene host-port ranges
        # (52000-59999), including this scene's own 58000-58999 allocation.
        for _ in range(100):
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            if not 52000 <= port <= 59999:
                break
        else:
            raise RuntimeError("could not allocate a Prefect API port")
        with (self.work / ".env").open("a") as stream:
            stream.write(
                "\nPREFECT_HOME=prefect\n"
                "PREFECT_SERVER_API_HOST=127.0.0.1\n"
                f"PREFECT_SERVER_API_PORT={port}\n"
                f"PREFECT_API_URL=http://127.0.0.1:{port}/api\n"
                "PREFECT_SERVER_ANALYTICS_ENABLED=false\n"
                f"WCS_PREFECT_WORK_POOL={PREFECT_POOL}\n"
            )
        self.exp(["prefect", "server", "start", "-d", "--server-only"], "prefect-server-start")
        settings = load_settings(self.work)
        deadline = time.time() + 180
        while True:
            data, _ = prefect_server.status(settings)
            if data["api_healthy"]:
                break
            if data["pid"] is not None and data["process_state"] != "running":
                raise RuntimeError("Prefect server exited; inspect " + data["log"])
            if time.time() > deadline:
                raise RuntimeError("Prefect server did not become healthy")
            time.sleep(0.2)
        with prefect_client(settings) as connection:
            try:
                connection.read_work_pool(PREFECT_POOL)
            except ObjectNotFound:
                connection.create_work_pool(
                    WorkPoolCreate(
                        name=PREFECT_POOL,
                        type="process",
                        base_job_template=ProcessWorker.get_default_base_job_template(),
                    )
                )
        worker_cwd = self.work / "worker-cwd"
        worker_cwd.mkdir(exist_ok=True)
        with (
            prefect_context(settings) as config,
            (self.output / "worker.log").open("ab") as log,
        ):
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "prefect",
                    "worker",
                    "start",
                    "--pool",
                    PREFECT_POOL,
                ],
                cwd=worker_cwd,
                env=subprocess_environment(config),
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        record.write_text(
            json.dumps(
                {
                    "pid": process.pid,
                    "created": psutil.Process(process.pid).create_time(),
                    "pool": PREFECT_POOL,
                    "port": port,
                },
                indent=2,
            )
        )
        print(
            f"[测试] 场景专用 Prefect server/worker 已启动（pool={PREFECT_POOL}，pid={process.pid}）。",
            flush=True,
        )

    def stop_prefect(self):
        record = self.work / "prefect.json"
        if record.exists():
            state = json.loads(record.read_text())
            try:
                process = psutil.Process(state["pid"])
                if process.create_time() == state["created"]:
                    children = process.children(recursive=True)
                    process.terminate()
                    process.wait()
                    psutil.wait_procs(children)
            except psutil.NoSuchProcess:
                pass
            record.unlink()
        env = self.work / ".env"
        if not env.exists():
            return
        settings = load_settings(self.work)
        if not settings.values.get("PREFECT_HOME"):
            return
        data, _ = prefect_server.status(settings)
        if data["pid"] is None and not data["api_healthy"]:
            return
        data, code = prefect_server.stop(settings)
        assert code == 0, data
        while data["process_state"] == "running":
            time.sleep(0.2)
            data, _ = prefect_server.status(settings)

    def reset(self, force=False, keep_output=False):
        self.stop_prefect()
        super().reset(force=force, keep_output=keep_output)

    # -- export ----------------------------------------------------------

    def export(self):
        entrypoint = str((self.repo / "workflows/testsuite/export.py").resolve()) + ":run"
        print(
            "[测试] 默认导出 workflow（不传 service）：按 "
            "io.webclonesuite.export-inputs 标签发现网站服务，执行并取回完整输入包。",
            flush=True,
        )
        destination = self.experiment / "exports"
        destination.mkdir(parents=True, exist_ok=True)
        result = self.exp(
            ["workflow", "run", entrypoint, str(self.experiment)],
            "export-workflow",
        )
        discovered = set()
        _collect_services(result, discovered)
        assert self.EXPORT_SELECTOR in discovered or self.EXPORT_SELECTOR in json.dumps(
            result, ensure_ascii=False
        ), (sorted(discovered), result)

        assert destination.is_dir(), destination
        first = self.verify_export(destination)
        evidence = self.work / "exports"
        if evidence.exists():
            shutil.rmtree(evidence)
        shutil.copytree(destination, evidence)

        before = self.container_hashes("export-hashes-before-failure")
        failed = self.execute(
            self.EXPORT_SELECTOR,
            ["sh", "-c", "WCS_EXPORT_FAIL_AFTER_ROUTES=1 sh /opt/wcs/export.sh"],
            "export-failure",
            expected=1,
        )
        assert failed["process_exit_code"] == 1, failed
        stderr = Path(failed["stderr"]).read_text() if failed.get("stderr") else ""
        assert "injected failure after route generation" in stderr, stderr[-3000:]
        assert self.container_hashes("export-hashes-after-failure") == before
        self.execute(
            self.EXPORT_SELECTOR,
            ["sh", "-c", "test -z \"$(ls -d /exports.staging.* 2>/dev/null)\""],
            "export-staging-clean",
        )
        print(
            "[通过] 注入导出中途失败后旧包各文件哈希不变，未产生半成品目录。",
            flush=True,
        )

        self.execute(self.EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-retry")
        retry = self.work / "exports-retry"
        retry.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                self.EXPORT_SELECTOR,
                "/exports/.",
                str(retry),
            ],
            "copy-metadata-retry",
        )
        second = self.verify_export(retry)
        assert _pairs(first["filtered"]) == _pairs(second["filtered"])
        assert _pairs(first["raw"]) == _pairs(second["raw"])
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (evidence / name).read_bytes() == (retry / name).read_bytes()
        assert first["schema_tables"] == second["schema_tables"]
        print("[通过] 重试导出后五件套来自同一完整批次。", flush=True)

        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                "ground/ground",
                str(destination / "schema.json"),
                "/workspace/schema.json",
            ],
            "copy-schema",
        )
        self.check("schema")

    def container_hashes(self, label):
        data = self.execute(
            self.EXPORT_SELECTOR,
            ["sh", "-c", "cd /exports && sha256sum *"],
            label,
        )
        hashes = {}
        for line in Path(data["stdout"]).read_text().splitlines():
            if line.strip():
                digest, name = line.split()
                hashes[name] = digest
        assert set(hashes) == EXPORT_FILES, hashes
        return hashes

    def verify_export(self, destination):
        destination = Path(destination)
        names = {path.name for path in destination.iterdir() if path.is_file()}
        assert names == EXPORT_FILES, (names, EXPORT_FILES)

        input_dir = self.repo / "docker/websites" / SITE / "input"
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).read_bytes() == (
                input_dir / name
            ).read_bytes(), name

        raw_document = json.loads((destination / "endpoints.raw.json").read_text())
        filtered_document = json.loads((destination / "endpoints.json").read_text())
        schema = json.loads((destination / "schema.json").read_text())
        rules = json.loads(
            (
                self.repo
                / "docker/websites"
                / SITE
                / "scripts/endpoint-exclusions.json"
            ).read_text()
        )
        raw = raw_document["endpoints"]
        filtered = filtered_document["endpoints"]
        assert raw_document["version"] == 1 and raw_document["website"] == SITE
        assert filtered_document["version"] == 1 and filtered_document["website"] == SITE

        expected = _apply_rules(raw, rules)
        assert _pairs(expected) == _pairs(filtered), "filtered endpoints differ from the rules"
        raw_by_pair = {}
        for entry in raw:
            for method in entry["methods"]:
                raw_by_pair[(entry["path"], method)] = entry
        for entry in filtered:
            for method in entry["methods"]:
                original = raw_by_pair[(entry["path"], method)]
                for key, value in entry.items():
                    if key not in ("path", "methods"):
                        assert value == original.get(key), (key, entry["path"])

        assert _pairs(filtered) >= REQUIRED_ENDPOINTS, REQUIRED_ENDPOINTS - _pairs(filtered)
        for rule in rules:
            matched = [
                entry
                for entry in raw
                if fnmatch.fnmatchcase(entry["path"], rule["path"])
            ]
            assert matched, rule
            removed = sum(
                len(
                    set(entry["methods"])
                    & {method.upper() for method in rule.get("methods", entry["methods"])}
                )
                for entry in matched
            )
            assert removed > 0, rule

        tables = {table["name"] for table in schema["tables"]}
        assert schema["version"] == 1 and schema["website"] == SITE
        assert schema["database"] == {"engine": "postgresql", "name": "website"}
        assert REQUIRED_SCHEMA_TABLES <= tables, REQUIRED_SCHEMA_TABLES - tables
        assert 70 <= len(tables) <= 200, len(tables)
        assert len(tables) == len(schema["tables"])
        print(
            f"[通过] {SITE}: {len(filtered)} 条筛除后路由（raw {len(raw)}）、"
            f"{len(tables)} 张表、{len(rules)} 条排除规则全部命中。",
            flush=True,
        )
        return {
            "raw": raw,
            "filtered": filtered,
            "schema_tables": sorted(tables),
        }


def _collect_services(document, found):
    if isinstance(document, dict):
        value = document.get("service")
        if isinstance(value, str):
            found.add(value)
        elif isinstance(value, list):
            found.update(item for item in value if isinstance(item, str))
        for item in document.values():
            _collect_services(item, found)
    elif isinstance(document, list):
        for item in document:
            _collect_services(item, found)
