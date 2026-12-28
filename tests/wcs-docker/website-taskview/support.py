"""TaskView scene mechanics; artifacts and resources belong to this workspace.

The shared :class:`tests.website_scene.WebsiteScene` helper is not registered for
TaskView: its ``SITES`` tuple drives the resource pool, it builds only
``target``/``serena``, it pulls ``postgres:16-bookworm``, and it exports from
``website/target``.  TaskView differs on every one of those points:

* runtime images are ``target``, ``api``, ``migration`` and ``serena``;
* the database image is the one declared by ``docker/websites/taskview/compose.yaml``
  (``postgres:16-alpine``), not Bookworm;
* Express routes only exist in the API process, so the export selector is
  ``website/api``;
* the api service needs Hub access to reach Mailu (``mail.test:25``) and the
  public internet, which the site's own ``compose.api-hub.yaml`` provides.

These choices are declared here explicitly instead of inheriting defaults that
would be wrong for this site.  Scene resources (experiment, second instance,
ledger, exports, logs) stay inside this directory.
"""

import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
OUTPUT = SCENE / "output"
WORK = OUTPUT / "run"
EXPERIMENT = WORK / "experiment"
SECOND = WORK / "second"

SITE = "taskview"

# --- explicit site declaration (used by test.py and reset.py) -----
BUILD_COMPOSE = REPO / "docker/websites/taskview/compose.build.yaml"
BUILD_SERVICES = ["target", "api", "migration", "serena"]
# TaskView has no Redis: pg-boss queues live in PostgreSQL and the worker runs
# inside the API process, so the only dependency image is the database.
DEPENDENCY_IMAGES = ["postgres:16-alpine"]
EXPORT_SELECTOR = "website/api"
DATABASE = {
    "engine": "postgresql",
    "image": "postgres:16-alpine",
    "name": "website",
    "user": "website",
}
# The scene keeps its own ledger (./state inside the work dir) so it must not
# share the repository pool: two independent ledgers would hand out the same
# /28 twice. 10.244.0.0/16 and ports 65000-65535 were taken on this daemon by
# other experiments and by a non-Docker listener on 65390.
RESOURCE_POOL = "10.246.0.0/16"
HOST_PORT_RANGE = "56000-56999"
BUSINESS_CAPABILITIES = (
    "magic-link",
    "password",
    "registration-confirm",
    "password-recovery",
    "password-change-code",
    "project-invite",
    "invite-email",
)

sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images  # noqa: E402
from website_scene import WebsiteScene  # noqa: E402
from wcs_recipe.yaml_io import dump_yaml, load_yaml  # noqa: E402


class TaskViewScene(WebsiteScene):
    # The Docker inventory snapshot can lose a concurrently removed container,
    # network or volume between listing and inspecting it. The CLI reports that
    # as incomplete_docker_observation before any operation starts (the workspace
    # observes the daemon before locating or mutating anything), so retrying the
    # same command is safe. This daemon is shared with other experiments that
    # start/stop containers while this scene runs.
    TRANSIENT_OBSERVATION = "incomplete_docker_observation"
    MAX_ATTEMPTS = 3

    def _transient_observation(self, label):
        try:
            document = json.loads((self.output / (label + ".json")).read_text())
        except (OSError, ValueError):
            return False
        return document.get("status") == "error" and any(
            entry.get("code") == self.TRANSIENT_OBSERVATION
            for entry in document.get("errors") or []
        )

    def _retry_transient(self, label, attempt):
        if attempt + 1 >= self.MAX_ATTEMPTS or not self._transient_observation(label):
            return False
        print(
            f"[重试] {label}: incomplete Docker observation; "
            f"attempt {attempt + 2}/{self.MAX_ATTEMPTS}",
            flush=True,
        )
        time.sleep(2)
        return True

    def cli(self, module, args, label, expected=0):
        if label not in ("up", "up-second"):
            for attempt in range(self.MAX_ATTEMPTS):
                try:
                    return super().cli(module, args, label, expected)
                except RuntimeError:
                    if not self._retry_transient(label, attempt):
                        raise
        for attempt in range(self.MAX_ATTEMPTS):
            # Long-running start: prove progress events are visible before the
            # final result file exists.
            observed = {}
            stopped = threading.Event()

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
                            if any(row["type"] == "wcs.command.progress" for row in rows):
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
            except RuntimeError:
                if not self._retry_transient(label, attempt):
                    raise
                # A retry must be able to observe live progress again.
                for name in (label + ".json", label + ".events.jsonl"):
                    (self.output / name).unlink(missing_ok=True)
                continue
            finally:
                stopped.set()
                thread.join()
            assert observed, "No live progress observed before final JSON"
            (self.output / (label + "-live-observation.json")).write_text(
                json.dumps(observed, indent=2) + "\n"
            )
            return result

    def setup(self):
        if self.work.exists():
            raise RuntimeError(f"请先执行 uv run python {self.scene / 'reset.py'}")
        shared = self.repo / "docker/shared"
        builds = [
            (shared / "compose.build.yaml", "coredns"),
            (shared / "compose.build.yaml", "vnc"),
            *(
                (shared / "mailu/compose.build.yaml", service)
                for service in ("mail", "resolver", "admin", "imap", "smtp")
            ),
            (self.repo / "docker/ground/compose.build.yaml", "ground"),
            *((BUILD_COMPOSE, service) for service in BUILD_SERVICES),
        ]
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
            ensure_images(self.scene, builds, pulls=DEPENDENCY_IMAGES)
        self.work.mkdir(parents=True)
        (self.work / ".env").write_text(
            "WCS_RESOURCE_STATE_DIR=./state\n"
            f"WCS_RESOURCE_IPV4_POOLS={RESOURCE_POOL}\n"
            f"WCS_RESOURCE_HOST_PORT_RANGES={HOST_PORT_RANGE}\n"
            "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n"
        )
        if proxy:
            with (self.work / ".env").open("a") as stream:
                stream.write(f"WCS_PROXY_URL={proxy}\n")
        source = self.repo / "experiments/testsuite/taskview/adapt.yaml"
        recipe = load_yaml(source)
        for group, fragments in recipe["projects"].items():
            recipe["projects"][group] = [
                str((source.parent / fragment).resolve()) for fragment in fragments
            ]
        recipe.pop("providers", None)
        # Ground must read/write the scene workspace as the invoking user so the
        # evidence copied back out on the host stays readable.
        host = self.work / "host.compose.yaml"
        host.write_text(
            dump_yaml(
                {
                    "services": {
                        "ground": {
                            "user": f"{os.getuid()}:{os.getgid()}",
                            "environment": {"HOME": "/workspace", "TMPDIR": "/tmp"},
                        }
                    }
                }
            )
        )
        recipe["projects"]["ground"].append(str(host))
        prepared = self.work / "experiment.yaml"
        prepared.write_text(dump_yaml(recipe))
        self.cli(
            "wcs_recipe.cli",
            ["assemble", str(prepared), "-dest", str(self.work / "assembled")],
            "assemble",
        )
        self.cli(
            "wcs_resource_manager",
            ["compose", "render", str(self.work / "assembled"), "-dest", str(self.experiment)],
            "render",
        )
        self.exp(["up", str(self.experiment)], "up")

    # --- export -----------------------------------------------------------
    def _copy_exports(self, destination):
        destination.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                EXPORT_SELECTOR,
                "/exports/.",
                str(destination),
            ],
            "copy-metadata-" + destination.name,
        )
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(destination.iterdir())
        }

    def _semantic_exports(self, destination):
        """Content comparison ignoring the generation timestamps."""

        def rows(name):
            return json.loads((destination / name).read_text())["endpoints"]

        def tables():
            document = json.loads((destination / "schema.json").read_text())
            return document["website"], document["tables"]

        return {
            "endpoints": rows("endpoints.json"),
            "raw": rows("endpoints.raw.json"),
            "schema": tables(),
            "initial": {
                name: hashlib.sha256((destination / name).read_bytes()).hexdigest()
                for name in (
                    "initial_rsg.json",
                    "initial_variables.json",
                    "provided_resource_values.json",
                )
            },
        }

    def export(self):
        site = self.repo / "docker/websites" / self.site
        destination = self.work / "exports"
        # 1. Produce the first complete bundle and keep it as the reference.
        self.execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-metadata")
        baseline = self._copy_exports(destination)
        baseline_content = self._semantic_exports(destination)

        # 2. Injected mid-way failure must leave the previous bundle untouched.
        failed = self.execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "WCS_EXPORT_FAIL_AFTER_ROUTES=1 sh /opt/wcs/export.sh"],
            "export-failure",
            1,
        )
        assert failed["process_exit_code"] != 0, failed
        preserved = self._copy_exports(self.work / "exports-after-failure")
        assert preserved == baseline, "injected failure replaced the previous bundle"

        # 3. A retry produces the same content, byte for byte in the initial files.
        retry = self.execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-retry")
        assert retry["process_exit_code"] == 0
        self._copy_exports(self.work / "exports-retry")
        assert self._semantic_exports(self.work / "exports-retry") == baseline_content, (
            "retry produced a different bundle"
        )

        for name in ("endpoints.json", "endpoints.raw.json", "schema.json"):
            assert (destination / name).is_file(), name
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).read_bytes() == (site / "input" / name).read_bytes()

        raw = json.loads((destination / "endpoints.raw.json").read_text())
        routes = json.loads((destination / "endpoints.json").read_text())
        schema = json.loads((destination / "schema.json").read_text())
        assert raw["website"] == routes["website"] == schema["website"] == SITE
        raw_rows = raw["endpoints"]
        rows = routes["endpoints"]
        assert raw_rows and rows

        import fnmatch

        rules = json.loads((site / "scripts/endpoint-exclusions.json").read_text())
        for rule in rules:
            matched = [
                row
                for row in raw_rows
                if fnmatch.fnmatchcase(row["path"], rule["path"])
            ]
            assert matched, f"exclusion rule matched no native route: {rule['path']}"
            for original in matched:
                # A rule without "methods" removes the whole path, exactly like
                # docker/shared/endpoint-tools/filter.py.
                removed = (
                    set(rule["methods"])
                    if "methods" in rule
                    else set(original["methods"])
                )
                kept = set(original["methods"]) - removed
                same = [
                    row
                    for row in rows
                    if row["path"] == original["path"]
                    and row.get("mount") == original.get("mount")
                    and row.get("native_route_path")
                    == original.get("native_route_path")
                ]
                if kept:
                    # The path stays with its remaining methods.
                    assert len(same) == 1 and set(same[0]["methods"]) == kept, (
                        rule,
                        original,
                        same,
                    )
                else:
                    assert not same, (rule, original, same)

        for row in rows:
            assert row["path"].startswith("/") and row["methods"]
            assert any(
                all(
                    value == original.get(key)
                    for key, value in row.items()
                    if key not in ("methods", "path")
                )
                for original in raw_rows
            ), row

        tables = {table["name"] for table in schema["tables"]}
        assert {
            "users",
            "organizations",
            "organization_members",
            "api_tokens",
            "goals",
            "tasks",
            "tags",
            "sprints",
            "time_entries",
            "invoices",
        } <= tables, sorted(tables)
        # The exporter lists every schema; "users" also exists in collaboration,
        # so select the authentication table explicitly instead of by name alone.
        users = next(
            table
            for table in schema["tables"]
            if table["name"] == "users" and table["schema"] == "tv_auth"
        )
        assert {"email", "login", "password", "block"} <= {
            column["name"] for column in users["columns"]
        }
        goals = next(table for table in schema["tables"] if table["name"] == "goals")
        assert "goals_one_inbox_per_org_uidx" in {
            index["name"] for index in goals["indexes"]
        }
        assert users["primary_key"] == ["id"], users["primary_key"]
        members = next(
            table for table in schema["tables"] if table["name"] == "organization_members"
        )
        assert any(
            key["columns"] == ["organization_id"]
            and key["references_table"] == "organizations"
            for key in members["foreign_keys"]
        ), members["foreign_keys"]
        assert any(
            key["columns"] == ["organization_id"]
            and key["references_table"] == "organizations"
            for key in goals["foreign_keys"]
        ), goals["foreign_keys"]

        # Independent native catalog cross-check through psql, outside the
        # exporter's own JSON document.
        catalog = self.execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "psql -XAtq -c \"select (select count(*) from pg_catalog.pg_class c "
                "join pg_catalog.pg_namespace n on n.oid = c.relnamespace "
                "where c.relkind in ('r','p') and n.nspname not in "
                "('pg_catalog','information_schema') and n.nspname not like 'pg_toast%' "
                "and n.nspname not like 'pg_temp_%') || '|' || "
                "(select string_agg(a.attname, ',' order by a.attnum) from "
                "pg_catalog.pg_attribute a join pg_catalog.pg_class c on c.oid = a.attrelid "
                "join pg_catalog.pg_namespace n on n.oid = c.relnamespace "
                "where n.nspname = 'tv_auth' and c.relname = 'users' "
                "and a.attnum > 0 and not a.attisdropped)\"",
            ],
            "schema-catalog-cross-check",
        )
        observed_count, observed_columns = (
            Path(catalog["stdout"]).read_text().strip().split("|", 1)
        )
        assert int(observed_count) == len(schema["tables"]), (
            observed_count,
            len(schema["tables"]),
        )
        assert observed_columns.split(",") == [
            column["name"] for column in users["columns"]
        ], observed_columns
        print(
            f"[通过] {self.site}: 原生 {len(raw_rows)} 条路由，筛除后 {len(rows)} 条，"
            f"{len(schema['tables'])} 张表；失败注入保留旧包，重试内容一致（初始文件逐字节一致）。",
            flush=True,
        )


def scene():
    return TaskViewScene(SCENE)
