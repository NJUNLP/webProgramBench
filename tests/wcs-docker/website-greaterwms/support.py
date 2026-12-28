"""GreaterWMS adaptation scene: explicit declarations and site-specific steps.

``tests/website_scene.py`` only registers six sites in ``SITES`` and hard-codes
their build services, pulled images, export selector and resource pool.  This
scene is declared explicitly here instead of extending that base class
silently:

* build services: ``target`` (Django/DRF/daphne, also the export service) and
  ``serena`` (independent Python + JavaScript analysis image);
* pulled dependencies: only ``postgres:16-bookworm`` (native Django PostgreSQL
  backend); there is no Redis, queue, search or object-storage service;
* export selector: ``website/target`` -- the single process serves the committed
  SPA and every business API;
* database: PostgreSQL 16, database/user ``website``, reached from Ground
  through the shared ``database-inspect`` fragment;
* resource pool: subnets and host ports allocated from the workspace
  borrowing ledger;
* business capabilities: zero-seed public registration (which seeds one
  company, one warehouse, master data, 79 demo staff + one administrator),
  token login, supplier/goods/warehouse CRUD, CSV export, native XLSX template
  import, ASN inbound (preload -> presort -> sorted -> movetobin -> stock),
  DN outbound (orderrelease -> picked -> dispatch -> POD), staff check-code
  login with lockout and administrator unlock, and the native API docs.
  There is no mail subsystem (no EMAIL_*/send_mail/smtplib anywhere in the
  source and no email field in the models), so the mail closure is recorded as
  not applicable instead of being simulated with manual SMTP.

The scene owns a local Prefect server/worker because the acceptance contract
requires running the default ``workflows/testsuite/export.py:run`` flow with no
explicit service selector.  Both live under ``output/run``, bind loopback only
on an available port and are stopped by
``reset.py``; no shared Prefect installation is touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import psutil
from dotenv import dotenv_values

SITE = "greaterwms"
SCENE_DIR = Path(__file__).resolve().parent
REPO = SCENE_DIR.parents[2]
# ``tests/`` is the parent of ``tests/wcs-docker``; shared helpers live there.
sys.path.insert(0, str(SCENE_DIR.parents[1]))

from image_support import ensure_images  # noqa: E402
from workspace_support import available_local_port, workspace_settings, write_workspace_settings
from website_scene import WebsiteScene  # noqa: E402
from wcs_cli import load_settings  # noqa: E402
from wcs_recipe.yaml_io import dump_yaml, load_yaml  # noqa: E402
from wcs_resource_manager.connection import docker_connection  # noqa: E402

SITE_DIR = REPO / "docker/websites" / SITE

BUILD_SERVICES = ("target", "serena")
PULL_IMAGES = ("postgres:16-bookworm",)
EXPECTED_WEBSITE_SERVICES = {"target", "database"}
EXPORT_SELECTOR = "website/target"

RESOURCE_POOL = workspace_settings(REPO).get("WCS_RESOURCE_IPV4_POOLS")
HOST_PORTS = workspace_settings(REPO).get("WCS_RESOURCE_HOST_PORT_RANGES")

ACCOUNT = "wcs_owner"
BROWSER_ACCOUNT = "wcs_browser"
PASSWORD = "Example-website-123!"
MARKER = "wcs-greaterwms-persistent"

SERENA_SYMBOLS = (
    ("utils/auth.py", "Authtication"),
    ("templates/src/boot/axios_request.js", "getBaseUrl"),
)

# Files owned by the workflow supervisor or produced by earlier pipeline steps.
# They live in the same output/ directory as the scene's own evidence and must
# survive reset.py.
PRESERVED_OUTPUT = {
    "batch-status.json",
    "final-report.md",
    "acceptance.md",
    "results.json",
    "workflow-results.json",
    "work-order.json",
    "preflight.json",
    "poll.py",
    "launch-claude.sh",
    "claude.pid",
    "claude-prompt.txt",
    "claude-stderr.log",
    "claude-stream.jsonl",
    "launcher.log",
    "supervisor-review.md",
    "build",
    # Precheck evidence produced by the workflow supervisor before the scene
    # ran; the scene does not own it, so reset.py must not delete it.
    "precheck",
    # Baseline evidence from the completed workflow / earlier acceptance run.
    # A reset must preserve it; the final follow-up run writes beside it.
    "accept-up",
    "accept-exports",
    "accept-scenarios",
    "evidence",
}


def _preserved_output(name):
    return (
        name in PRESERVED_OUTPUT
        # Per-phase acceptance evidence directories (accept-up, accept-exports,
        # accept-scenarios) are human-review artifacts, not disposable run state.
        or name.startswith("accept")
        or name.startswith("supervisor")
        or name.startswith("final-report")
        or name.startswith("claude")
        or name.startswith("followup")
        or name.startswith("baseline")
        or name == "launch-followup.sh"
        or name.startswith("batch-status")
    )


class GreaterWmsScene(WebsiteScene):
    # ``up`` starts six projects and waits for health; progress events must be
    # observable while the command is still running.
    LIVE_LABELS = ("up", "up-second", "recreate-up")

    def __init__(self, scene):
        super().__init__(scene)
        self.account = None

    # ------------------------------------------------------------------ commands
    # ``wcs-exp`` pins a complete Docker inventory before acting. This machine's
    # daemon is shared with other repositories' experiments that start, stop and
    # remove resources while this scene runs, so the inventory can be observed
    # as incomplete even though the command is read-only with respect to the
    # reservation. Retry only that documented transient code; any real failure
    # still stops the run immediately.
    TRANSIENT_OBSERVATION = "incomplete_docker_observation"
    MAX_ATTEMPTS = 20

    def _transient_observation(self, label):
        try:
            document = json.loads((self.output / (label + ".json")).read_text())
        except (OSError, ValueError):
            return False
        if document.get("status") != "error":
            return False
        if any(
            entry.get("code") == self.TRANSIENT_OBSERVATION
            for entry in document.get("errors") or []
        ):
            return True
        # The default export workflow runs the same pinned-inventory command
        # inside a Prefect subflow, so the transient can surface as a failed
        # flow run instead of a CLI error envelope.
        state_message = (document.get("data") or {}).get("state_message") or ""
        return "Cannot obtain a complete inventory from the pinned daemon" in state_message

    def cli(self, module, args, label, expected=0):
        for attempt in range(self.MAX_ATTEMPTS):
            try:
                return self._cli_once(module, args, label, expected)
            except RuntimeError:
                if (
                    attempt + 1 >= self.MAX_ATTEMPTS
                    or not self._transient_observation(label)
                ):
                    raise
                print(
                    "[重试] {}: Docker 清单被并发实验打断，10s 后重试（{}/{}）".format(
                        label, attempt + 2, self.MAX_ATTEMPTS
                    ),
                    flush=True,
                )
                time.sleep(10)

    def _cli_once(self, module, args, label, expected):
        import threading

        if label not in self.LIVE_LABELS:
            result = super().cli(module, args, label, expected)
            # An expected-failure command also exits non-zero when the pinned
            # Docker inventory is incomplete. That is not the injected failure,
            # so signal a retry instead of accepting the transient as success.
            if expected != 0 and self._transient_observation(label):
                raise RuntimeError(
                    "{}: transient Docker observation during expected failure".format(
                        label
                    )
                )
            # Expected-failure commands carry ``data: null`` in their error
            # envelope; ``execute`` still reads stdout/stderr keys from it.
            return result if result is not None else {}
        # A retried attempt must not see the previous attempt's result file,
        # otherwise the progress watcher treats the command as already finished.
        for suffix in (".json", ".events.jsonl"):
            stale = self.output / (label + suffix)
            if stale.exists():
                stale.unlink()
        observed = {}
        stopped = threading.Event()

        def watch():
            while not stopped.wait(0.05):
                events = self.output / (label + ".events.jsonl")
                result_file = self.output / (label + ".json")
                if not events.exists() or result_file.exists():
                    continue
                try:
                    rows = [
                        json.loads(line)
                        for line in events.read_text().splitlines()
                        if line.strip()
                    ]
                except (ValueError, OSError):
                    continue
                progress = [
                    row for row in rows
                    if row.get("type") == "wcs.command.progress"
                ]
                if progress:
                    observed.update(
                        progress_visible_before_result=True,
                        event_count=len(rows),
                        first_phase=progress[0].get("data", {}).get("phase"),
                    )
                    return

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        try:
            result = super().cli(module, args, label, expected)
        finally:
            stopped.set()
            thread.join()
        assert observed, (
            "no progress event was visible while {} was still running".format(label)
        )
        (self.output / (label + "-live-observation.json")).write_text(
            json.dumps(observed, indent=2) + "\n"
        )
        print(
            "[通过] {} 的进度事件在命令结束前可见（{} 条事件，phase={}）。".format(
                label, observed["event_count"], observed["first_phase"]
            ),
            flush=True,
        )
        return result

    # ------------------------------------------------------------------- setup
    def setup(self):
        if self.work.exists():
            raise RuntimeError(f"请先执行 uv run python {self.scene / 'reset.py'}")
        shared = self.repo / "docker/shared"
        build = SITE_DIR / "compose.build.yaml"
        builds = [(shared / "compose.build.yaml", s) for s in ("coredns", "vnc")]
        builds += [
            (shared / "mailu/compose.build.yaml", s)
            for s in ("mail", "resolver", "admin", "imap", "smtp")
        ]
        builds += [(self.repo / "docker/ground/compose.build.yaml", "ground")]
        builds += [(build, service) for service in BUILD_SERVICES]
        proxy = dotenv_values(self.repo / ".env").get("WCS_PROXY_URL")
        native_proxy = (
            {
                key: proxy
                for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
            }
            if proxy
            else {}
        )
        with patch.dict(os.environ, native_proxy):
            ensure_images(self.scene, builds, pulls=list(PULL_IMAGES))
        self.work.mkdir(parents=True)
        write_workspace_settings(self.repo, self.work)
        self._configure_prefect()
        source = self.repo / "experiments/testsuite" / SITE / "adapt.yaml"
        recipe = load_yaml(source)
        for group, fragments in recipe["projects"].items():
            recipe["projects"][group] = [
                str((source.parent / fragment).resolve())
                for fragment in fragments
            ]
        recipe.pop("models", None)
        prepared = self.work / "experiment.yaml"
        prepared.write_text(dump_yaml(recipe))
        self.cli(
            "wcs_recipe.cli",
            ["assemble", str(prepared), "-dest", str(self.work / "assembled")],
            "assemble",
        )
        self.cli(
            "wcs_resource_manager",
            [
                "compose",
                "render",
                str(self.work / "assembled"),
                "-dest",
                str(self.experiment),
            ],
            "render",
        )
        services = set(
            load_yaml(self.experiment / "website.compose.yaml").get("services", {})
        )
        assert services == EXPECTED_WEBSITE_SERVICES, services
        self.exp(["up", str(self.experiment)], "up")
        self._start_prefect()

    def _configure_prefect(self):
        port = available_local_port()
        home = self.work / "prefect"
        with (self.work / ".env").open("a") as stream:
            stream.write(
                f"PREFECT_HOME={home}\n"
                "PREFECT_SERVER_API_HOST=127.0.0.1\n"
                f"PREFECT_SERVER_API_PORT={port}\n"
                f"PREFECT_API_URL=http://127.0.0.1:{port}/api\n"
                "PREFECT_SERVER_ANALYTICS_ENABLED=false\n"
                "WCS_PREFECT_WORK_POOL=wcs-greaterwms\n"
            )

    def _start_prefect(self):
        from prefect.client.schemas.actions import WorkPoolCreate
        from prefect.workers.process import ProcessWorker
        from wcs_exp import prefect_server
        from wcs_exp.prefect_config import client, prefect_context, subprocess_environment

        self.cli(
            "wcs_exp",
            ["prefect", "server", "start", "-d", "--server-only"],
            "prefect-start",
        )
        settings = load_settings(self.work)
        while True:
            data, _ = prefect_server.status(settings)
            if data["api_healthy"]:
                break
            if data["pid"] is not None and data["process_state"] != "running":
                raise RuntimeError(f"Prefect server exited; inspect {data['log']}")
            time.sleep(0.1)
        with client(settings) as connection:
            connection.create_work_pool(
                WorkPoolCreate(
                    name="wcs-greaterwms",
                    type="process",
                    base_job_template=ProcessWorker.get_default_base_job_template(),
                )
            )
        worker_cwd = self.work / "worker-cwd"
        worker_cwd.mkdir()
        # The shared host's /tmp/runner_storage belongs to another user, so the
        # Prefect process worker must keep its runner storage inside the scene.
        worker_tmp = self.work / "prefect" / "tmp"
        worker_tmp.mkdir(parents=True, exist_ok=True)
        with prefect_context(settings) as config, (self.work / "worker.log").open(
            "ab"
        ) as log:
            environment = subprocess_environment(config)
            environment["TMPDIR"] = str(worker_tmp)
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "prefect",
                    "worker",
                    "start",
                    "--pool",
                    "wcs-greaterwms",
                ],
                cwd=worker_cwd,
                env=environment,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        (self.work / "worker.json").write_text(
            json.dumps(
                {"pid": process.pid, "created": psutil.Process(process.pid).create_time()}
            )
        )

    def _stop_prefect(self):
        record = self.work / "worker.json"
        if record.exists():
            info = json.loads(record.read_text())
            try:
                process = psutil.Process(info["pid"])
                if (
                    process.create_time() == info["created"]
                    and process.status() != psutil.STATUS_ZOMBIE
                ):
                    children = process.children(recursive=True)
                    process.terminate()
                    process.wait()
                    psutil.wait_procs(children)
            except psutil.NoSuchProcess:
                pass
            record.unlink()
        env = self.work / ".env"
        if env.exists():
            settings = load_settings(self.work)
            if settings.values.get("PREFECT_HOME"):
                from wcs_exp import prefect_server

                try:
                    data, code = prefect_server.stop(settings)
                    while (
                        code == 0
                        and data.get("process_state") == "running"
                        and data.get("pid")
                    ):
                        time.sleep(0.1)
                        data["process_state"] = prefect_server._process_state(
                            data["pid"]
                        )
                except Exception as error:  # server may never have started
                    print(f"[Prefect] stop skipped: {error}", flush=True)

    # ------------------------------------------------------------------- source
    def source(self, label="source"):
        super().source(label)
        result = self.execute(
            "analysis/serena",
            ["cat", "/opt/wcs/serena-probe.json"],
            f"{label}-build-receipt",
        )
        receipt = json.loads(Path(result["stdout"]).read_text())
        relative_path, symbol = SERENA_SYMBOLS[1]
        expected = hashlib.sha256(
            (SITE_DIR / "src" / relative_path).read_bytes()
        ).hexdigest()
        assert receipt["project_root"] == "/source", receipt
        assert receipt["data_folder"] == "/var/lib/wcs/serena", receipt
        assert receipt["indexed_files"] > 0, receipt
        assert any("cache" in item for item in receipt["cache_files"]), receipt
        assert receipt["symbol"] == symbol, receipt
        assert receipt["source_sha256"] == expected, receipt
        print(
            "[通过] Serena 构建回执：{} 个源文件已索引，{}::{} 的 sha256 与当前源码一致。".format(
                receipt["indexed_files"], relative_path, symbol
            ),
            flush=True,
        )

    # ------------------------------------------------------------------- export
    def export(self):
        print(
            "[测试] 默认 workflow（不传 service）按 io.webclonesuite.export-inputs "
            "发现 website/target；随后在真实交付边界注入失败，验证旧批次不变。",
            flush=True,
        )
        entrypoint = str(self.repo / "workflows/testsuite/export.py") + ":run"
        (self.experiment / "exports").mkdir(exist_ok=True)
        workflow = self.cli(
            "wcs_exp",
            ["workflow", "run", entrypoint, str(self.experiment)],
            "export-workflow",
        )
        assert workflow["state_type"] == "COMPLETED", workflow
        assert workflow.get("parameters") == {}, workflow.get("parameters")
        services = {
            item["service"] for item in workflow.get("remote_executions", [])
        }
        assert services == {EXPORT_SELECTOR}, services
        assert all(
            item["process_exit_code"] == 0
            for item in workflow.get("remote_executions", [])
        ), workflow.get("remote_executions")
        tasks = workflow.get("tasks", [])
        # Prefect appends a short suffix to task run names (``-009``/``-ed9``).
        task_names = [task["name"] for task in tasks]
        for expected in ("export-website-json", "collect-website-inputs"):
            assert any(name.startswith(expected) for name in task_names), task_names
        assert all(task["state_type"] == "COMPLETED" for task in tasks), tasks
        destination = self.experiment / "exports"
        self._verify_bundle(destination)
        print(
            "[通过] 默认 workflow 从未指定 service 的情况下发现并执行了 {}。".format(
                EXPORT_SELECTOR
            ),
            flush=True,
        )

        local_before = self._host_bundle(destination)
        # Failure-reporting check on a separate directory, not a partial copy
        # into destination. The native host collector remains nontransactional.
        failed_copy = self.work / "failed-copy"
        failed_copy.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                EXPORT_SELECTOR,
                "/nonexistent-wcs-export/.",
                str(failed_copy),
            ],
            "copy-metadata-failure",
            expected=1,
        )
        assert self._host_bundle(destination) == local_before, (
            "missing-source copy into a separate directory changed the retrieved bundle"
        )

        before = self._container_bundle("export-hashes-before")
        for variable, label, code in (
            ("WCS_EXPORT_FAIL_AFTER_ROUTES", "export-failure-routes", 23),
            ("WCS_EXPORT_FAIL_BEFORE_PUBLISH", "export-failure-publish", 24),
        ):
            self.execute(
                EXPORT_SELECTOR,
                ["sh", "-c", f"{variable}=1 sh /opt/wcs/export.sh"],
                label,
                expected=1,
            )
            after = self._container_bundle(label + "-hashes")
            assert after == before, (
                f"{variable} changed the published bundle"
            )

        # Post-publication failure: the pointer already names the new batch, so
        # the interrupted script must leave that batch readable instead of its
        # EXIT trap deleting the directory that current points at. This is the
        # boundary the pre-publication injections above do not cover.
        self.execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "WCS_EXPORT_FAIL_AFTER_PUBLISH=1 sh /opt/wcs/export.sh"],
            "export-failure-published",
            expected=1,
        )
        published = self._container_bundle("export-hashes-after-publish-failure")
        assert published["names"], published
        self.execute(
            EXPORT_SELECTOR,
            ["sh", "-c", 'test -d /exports && test -d "$(readlink -f /exports)"'],
            "export-published-batch-intact",
        )

        self.execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-retry")
        retry = self.work / "exports-retry"
        retry.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                EXPORT_SELECTOR,
                "/exports/.",
                str(retry),
            ],
            "copy-metadata-retry",
        )
        assert self._route_set(destination / "endpoints.json") == self._route_set(
            retry / "endpoints.json"
        )
        assert self._table_names(destination / "schema.json") == self._table_names(
            retry / "schema.json"
        )
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).read_bytes() == (retry / name).read_bytes()
        after_retry = self._container_bundle("export-hashes-after-retry")
        assert after_retry["link"] != before["link"], (
            before["link"],
            after_retry["link"],
        )
        for name in ("initial_rsg.json", "initial_variables.json", "provided_resource_values.json"):
            assert after_retry["hashes"][name] == before["hashes"][name]
        print(
            "[通过] 两次中途失败均保留旧批次；重试批次的路由/表/初始快照与首包一致。",
            flush=True,
        )
        self._independent_audit(destination)

    def _verify_bundle(self, destination):
        required = (
            "endpoints.json",
            "endpoints.raw.json",
            "endpoints.registry.json",
            "native-coverage.json",
            "openapi.native.json",
            "native-generation.log",
            "native-validation.json",
            "schema.json",
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        )
        for name in required:
            assert (destination / name).is_file(), name
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).read_bytes() == (
                SITE_DIR / "input" / name
            ).read_bytes(), name
        endpoints = json.loads((destination / "endpoints.json").read_text())
        raw = json.loads((destination / "endpoints.raw.json").read_text())
        rules = json.loads((SITE_DIR / "scripts/endpoint-exclusions.json").read_text())
        rows = endpoints["endpoints"]
        source_rows = raw["endpoints"]
        assert rows and source_rows
        assert raw.get("native_artifact") == "openapi.native.json"
        for rule in rules:
            matched = [
                row for row in source_rows
                if self._matches(row["path"], rule["path"])
            ]
            assert matched, rule["path"]
            removed = 0
            for row in matched:
                if "methods" in rule:
                    wanted = {m.upper() for m in rule["methods"]}
                    removed += len([m for m in row["methods"] if m.upper() in wanted])
                else:
                    removed += len(row["methods"])
            assert removed > 0, rule["path"]
        expected = []
        for row in source_rows:
            methods = list(row["methods"])
            for rule in rules:
                if self._matches(row["path"], rule["path"]):
                    removed = {m.upper() for m in rule.get("methods", methods)}
                    methods = [m for m in methods if m.upper() not in removed]
            if methods:
                copy = dict(row)
                copy["methods"] = methods
                expected.append(copy)
        assert expected == rows, "endpoints.json is not the filtered raw registry"
        for row in rows:
            assert row["methods"] and row["path"].startswith("/")
            # The native document is emitted per path/method, so the same path
            # appears several times with different operation metadata. Match the
            # exact method pair instead of the first row for the path; otherwise
            # a POST row would be compared with the GET operation metadata.
            original = next(
                item
                for item in source_rows
                if item["path"] == row["path"]
                and set(item["methods"]) == set(row["methods"])
            )
            assert all(
                value == original.get(key)
                for key, value in row.items()
                if key != "methods"
            )
        coverage = json.loads((destination / "native-coverage.json").read_text())
        assert coverage["unmatched_native_operations"] == [], coverage
        assert coverage["native_operations"] > 0, coverage
        registry = json.loads((destination / "endpoints.registry.json").read_text())
        assert registry["reconciliation"]["registry_rows"] == len(
            registry["endpoints"]
        )
        assert registry["reconciliation"]["drf_paths_matched"] > 0
        schema = json.loads((destination / "schema.json").read_text())
        assert schema["database"]["engine"] == "postgresql", schema["database"]
        tables = {table["name"] for table in schema["tables"]}
        assert {
            "django_migrations",
            "auth_user",
            "user_profile",
            "staff",
            "stafftype",
            "binproperty",
            "company",
            "warehouse",
            "supplier",
            "customer",
            "driver",
            "capital",
            "goods",
            "binset",
            "binsize",
            "transportationfee",
            "asnlist",
            "asndetail",
            "dnlist",
            "dndetail",
            "pickinglist",
            "stocklist",
            "stockbin",
            "scanner",
        } <= tables, sorted(tables)
        assert len(tables) >= 40, len(tables)
        pairs = {
            (row["path"], method)
            for row in rows
            for method in row["methods"]
        }
        for path, method in (
            ("/", "GET"),
            ("/register/", "POST"),
            ("/login/", "POST"),
            ("/supplier/", "GET"),
            ("/supplier/", "POST"),
            ("/asn/list/", "GET"),
            ("/asn/list/", "POST"),
            ("/dn/list/", "GET"),
            ("/dn/list/", "POST"),
            ("/warehouse/multiple/", "GET"),
            ("/api/", "GET"),
            ("/api/docs/", "GET"),
        ):
            assert (path, method) in pairs, (path, method, sorted(pairs))
        for path in (
            "/admin/",
            "/admin/login/",
            "/api-auth/login/",
            "/api-auth/logout/",
            "/robots.txt",
            "/myip/",
            "/favicon.ico",
            "/statics/baseurl.txt",
            "/media/upload_example/supplier_en.xlsx",
            "/static/admin/css/base.css",
        ):
            assert not any(row["path"] == path for row in rows), path

    @staticmethod
    def _matches(path, pattern):
        import fnmatch

        return fnmatch.fnmatchcase(path, pattern)

    def _container_bundle(self, label):
        listing = self.execute(
            EXPORT_SELECTOR, ["sh", "-c", "ls -1 /exports"], label + "-list"
        )
        names = sorted(Path(listing["stdout"]).read_text().split())
        assert names, "exported bundle is empty"
        result = self.execute(
            EXPORT_SELECTOR,
            ["sha256sum", *[f"/exports/{name}" for name in names]],
            label,
        )
        hashes = {}
        for line in Path(result["stdout"]).read_text().splitlines():
            digest, path = line.split()
            hashes[path.rsplit("/", 1)[-1]] = digest
        link = self.execute(
            EXPORT_SELECTOR, ["readlink", "-f", "/exports"], label + "-link"
        )
        return {
            "names": names,
            "hashes": hashes,
            "link": Path(link["stdout"]).read_text().strip(),
        }

    @staticmethod
    def _host_bundle(directory):
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(directory.iterdir())
            if path.is_file()
        }

    @staticmethod
    def _route_set(path):
        return {
            (row["path"], tuple(sorted(row["methods"])))
            for row in json.loads(path.read_text())["endpoints"]
        }

    @staticmethod
    def _table_names(path):
        return {table["name"] for table in json.loads(path.read_text())["tables"]}

    def _independent_audit(self, destination):
        print(
            "[测试] 在 target 内用第二份原生事实源重新推导路由，并把 schema.json "
            "与运行中的 PostgreSQL 系统目录逐表/列/主外键/索引对照。",
            flush=True,
        )
        self.execute(EXPORT_SELECTOR, ["mkdir", "-p", "/tmp/wcs-audit"], "make-audit-dir")
        for name in (
            "endpoints.json",
            "endpoints.raw.json",
            "endpoints.registry.json",
            "native-coverage.json",
            "openapi.native.json",
            "schema.json",
        ):
            self.exp(
                [
                    "copy",
                    "in",
                    str(self.experiment),
                    EXPORT_SELECTOR,
                    str(destination / name),
                    f"/tmp/wcs-audit/{name}",
                ],
                "copy-audit-" + name.replace(".", "-"),
            )
        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                EXPORT_SELECTOR,
                str(SITE_DIR / "scripts/endpoint-exclusions.json"),
                "/tmp/wcs-audit/endpoint-exclusions.json",
            ],
            "copy-audit-exclusions",
        )
        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                EXPORT_SELECTOR,
                str(self.scene / "inputs/export-audit.py"),
                "/tmp/wcs-audit/export-audit.py",
            ],
            "copy-audit-script",
        )
        self.execute(
            EXPORT_SELECTOR,
            ["python3", "/tmp/wcs-audit/export-audit.py", "/tmp/wcs-audit"],
            "independent-audit",
        )
        report = self.work / "independent-audit.json"
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                EXPORT_SELECTOR,
                "/tmp/wcs-audit/audit.json",
                str(report),
            ],
            "copy-independent-audit",
        )
        summary = json.loads(report.read_text())
        assert summary["ok"] is True, summary
        assert summary["unmatched_native_operations"] == []
        assert summary["drf_pairs"] > 0 and summary["resolver_leaves"] > 0
        assert summary["tables"] >= 40
        assert summary["pk_checked"] > 0 and summary["indexes_checked"] > 0
        print(
            "[通过] 独立审计：resolver leaves={}，DRF pairs={}，原生 OpenAPI operations={}，"
            "表={}，列={}，主键={}，外键={}，索引={}。".format(
                summary["resolver_leaves"],
                summary["drf_pairs"],
                summary["native_operations"],
                summary["tables"],
                summary["columns_checked"],
                summary["pk_checked"],
                summary["fk_checked"],
                summary["indexes_checked"],
            ),
            flush=True,
        )

    # ---------------------------------------------------------------- isolation
    def check_in(self, directory, mode, label):
        return self.exp(
            [
                "exec",
                str(directory),
                "ground/ground",
                "--",
                "python3",
                "/workspace/check.py",
                mode,
            ],
            label,
        )

    def isolation(self):
        print(
            "[测试] 同一 assembled 渲染第二实例并同时启动：两个实验使用相同 "
            "website.test 域名和相同合成用户名注册，数据与 media 卷互不可见。",
            flush=True,
        )
        other = self.work / "second"
        self.cli(
            "wcs_resource_manager",
            ["compose", "render", str(self.work / "assembled"), "-dest", str(other)],
            "render-second",
        )
        self.exp(["up", str(other)], "up-second")
        second_document = json.loads(
            (self.output / "render-second.json").read_text()
        )["data"]["projects"]
        first_document = json.loads(
            (self.output / "render.json").read_text()
        )["data"]["projects"]
        first_website = [
            project["name"] for project in first_document
            if project["group"] == "website"
        ]
        second_website = [
            project["name"] for project in second_document
            if project["group"] == "website"
        ]
        with closing(docker_connection().client()) as client:
            first_volumes = {
                volume.name
                for project in first_website
                for volume in client.volumes.list(
                    filters={"label": f"com.docker.compose.project={project}"}
                )
            }
            second_volumes = {
                volume.name
                for project in second_website
                for volume in client.volumes.list(
                    filters={"label": f"com.docker.compose.project={project}"}
                )
            }
        assert first_volumes and second_volumes, (first_volumes, second_volumes)
        assert len(first_volumes) >= 2 and len(second_volumes) >= 2, (
            first_volumes,
            second_volumes,
        )
        assert first_volumes.isdisjoint(second_volumes), (
            first_volumes & second_volumes
        )
        for source, target in (
            (self.repo / "tests/website_checks.py", "/workspace/website_checks.py"),
            (self.scene / "inputs/check.py", "/workspace/check.py"),
            (SITE_DIR / "serena/probe.json", "/workspace/probe.json"),
        ):
            self.exp(
                [
                    "copy",
                    "in",
                    str(other),
                    "ground/ground",
                    str(source),
                    target,
                ],
                "second-copy-" + source.stem,
            )
        self.check_in(other, "register_second", "second-register")
        peer = self.work / "second-instance.json"
        self.exp(
            [
                "copy",
                "out",
                str(other),
                "ground/ground",
                "/workspace/results/created-second.json",
                str(peer),
            ],
            "copy-second-account",
        )
        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                "ground/ground",
                str(peer),
                "/workspace/second.json",
            ],
            "copy-second-into-first",
        )
        self.check("isolated")
        self.exp(["destroy", str(other)], "destroy-second")
        self.check("persistent")
        print(
            "[通过] 两实例同时运行且同域名同用户名，业务标记与数据库/媒体卷互不可见。",
            flush=True,
        )

    # ----------------------------------------------------------------- recreate
    def check(self, mode):
        super().check(mode)
        if mode == "persistent" and self.account:
            self._persistent_media()
        elif mode == "fresh":
            self._fresh_media()

    def load_account(self):
        destination = self.work / "account.json"
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                "ground/ground",
                "/workspace/results/account.json",
                str(destination),
            ],
            "copy-account",
        )
        self.account = json.loads(destination.read_text())
        return self.account

    def _persistent_media(self, label="persistent-media"):
        openid = self.account["openid"]
        result = self.execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "test -d /GreaterWMS/media/{0}/win32 && "
                "test -d /GreaterWMS/media/{0}/linux && "
                "test -d /GreaterWMS/media/{0}/darwin && "
                "ls -1 /GreaterWMS/media/upload_example/*.xlsx | wc -l".format(openid),
            ],
            label,
        )
        assert Path(result["stdout"]).read_text().strip().splitlines()[-1] == "6"

    def _fresh_media(self):
        result = self.execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "test -d /GreaterWMS/media/win32 && "
                "test -d /GreaterWMS/media/linux && "
                "test -d /GreaterWMS/media/darwin && "
                "ls -1 /GreaterWMS/media/upload_example/*.xlsx | wc -l",
            ],
            "fresh-media",
        )
        text = Path(result["stdout"]).read_text().strip().splitlines()
        assert text[-1] == "6", text
        openid = (self.account or {}).get("openid")
        if openid:
            check = self.execute(
                EXPORT_SELECTOR,
                ["sh", "-c", f"test ! -e /GreaterWMS/media/{openid}"],
                "fresh-media-tenant-gone",
            )
            assert Path(check["stdout"]).read_text() == ""

    # --------------------------------------------------------------- lifecycle
    def reset(self, force=False, keep_output=False):
        other = self.work / "second"
        try:
            if (other / "experiment.yaml").exists():
                self.exp(["destroy", str(other)], "reset-second")
            if (self.experiment / "experiment.yaml").exists():
                self.logs()
                projects = self.projects()
                result = self.exp(["destroy", str(self.experiment)], "reset-destroy")
                assert result["reservation_state"] == "released"
                with closing(docker_connection().client()) as client:
                    for project in projects.values():
                        filters = {"label": f"com.docker.compose.project={project}"}
                        assert not client.containers.list(all=True, filters=filters)
                        assert not client.networks.list(filters=filters)
                        assert not client.volumes.list(filters=filters)
                import sqlite3

                with sqlite3.connect(
                    "file:{}?mode=ro".format(
                        load_settings(self.work).path("WCS_RESOURCE_STATE_DIR")
                        / "ledger.sqlite3"
                    ),
                    uri=True,
                ) as ledger:
                    assert ledger.execute(
                        "SELECT count(*) FROM borrowings WHERE workspace IN (?, ?)",
                        (str(self.experiment.resolve()), str(other.resolve())),
                    ).fetchone() == (0,)
        finally:
            if self.work.exists():
                self._stop_prefect()
        if force:
            print(
                "[镜像保留] website/Serena/Ground/Mailu/CoreDNS/VNC 都是产品镜像或拉取依赖，"
                "本场景没有测试专用镜像。",
                flush=True,
            )
        if not keep_output:
            self._clean_output()
        print(f"[复位完成] {self.scene}", flush=True)

    def _clean_output(self):
        if not self.output.exists():
            return
        for path in self.output.iterdir():
            if _preserved_output(path.name):
                continue
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
        for name in ("__pycache__", ".pytest_cache"):
            path = self.scene / name
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.exists():
                shutil.rmtree(path)
        print(
            "[证据保留] output/ 中的 supervisor 文件、构建日志 build/ 与验收记录未删除。",
            flush=True,
        )
