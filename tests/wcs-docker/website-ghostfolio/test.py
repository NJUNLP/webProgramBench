"""Ghostfolio website scene: build, business, export, isolation and reset."""

import fnmatch
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from website_scene import SITE_PROFILES, WebsiteScene

SCENE = Path(__file__).resolve().parent


class GhostfolioScene(WebsiteScene):
    def banner(self):
        profile = SITE_PROFILES[self.site]
        return (
            "ghostfolio: security token 登录、首用户 ADMIN、MANUAL 活动、"
            "Redis/Bull 组合计算、原生导出、双实例隔离与重置；"
            f"构建服务={self.build_services()}；依赖镜像={self.dependency_images()}；"
            f"导出={self.export_selector()}；数据库=website/database；"
            f"资源池={profile['ipv4_pool']}；端口={profile['host_port_range']}。"
        )

    def cli(self, module, args, label, expected=0):
        # The long environment start must prove that the event stream is
        # consumable while the command is still running, not only after the
        # final result file exists.
        if label not in ("up", "up-second"):
            return super().cli(module, args, label, expected)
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
                            if line.strip()
                        ]
                        if any(
                            row.get("type") == "wcs.command.progress"
                            for row in rows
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
            document = super().cli(module, args, label, expected)
        finally:
            stopped.set()
            thread.join()
        assert observed, f"{label}: no live progress observed before final JSON"
        (self.output / (label + "-live-observation.json")).write_text(
            json.dumps(observed, indent=2) + "\n"
        )
        return document

    def run(self, *, after_business=None):
        try:
            super().run(after_business=after_business)
        finally:
            self.export_results()

    def export_results(self):
        """Copy the container-side receipts into this scene, never elsewhere."""
        destination = self.output / "results"
        for name, experiment in (
            ("first", self.experiment),
            ("second", self.work / "second"),
        ):
            if not (experiment / "experiment.yaml").exists():
                continue
            target = destination / name
            target.mkdir(parents=True, exist_ok=True)
            try:
                self.exp(
                    [
                        "copy",
                        "out",
                        str(experiment),
                        "ground/ground",
                        "/workspace/results/.",
                        str(target),
                    ],
                    f"copy-results-{name}",
                )
            except Exception as error:  # keep the primary failure visible
                print(f"[警告] {name} 业务回执未复制: {error}", flush=True)

    def recreate(self):
        super().recreate()
        # After down -v the database is empty again; the native first-signup
        # rule must grant ADMIN to the next registrant.
        self.check("first-admin")

    def export(self):
        super().export()
        self.audit_exclusion_rules()
        self.audit_schema_matches_database()
        self.audit_export_failure_protection()

    def audit_exclusion_rules(self):
        exports = self.work / "exports"
        raw = json.loads((exports / "endpoints.raw.json").read_text())["endpoints"]
        kept = json.loads((exports / "endpoints.json").read_text())["endpoints"]
        rules = json.loads(
            (
                self.repo
                / "docker/websites/ghostfolio/scripts/endpoint-exclusions.json"
            ).read_text()
        )

        def index(rows):
            result = {}
            for row in rows:
                result.setdefault(row["path"], set()).update(
                    method.upper() for method in row["methods"]
                )
            return result

        raw_index = index(raw)
        kept_index = index(kept)
        assert len(kept) < len(raw), (len(kept), len(raw))

        # Every kept method comes from the raw native inventory unchanged.
        for path, methods in kept_index.items():
            assert path in raw_index, path
            assert methods <= raw_index[path], (path, methods, raw_index[path])

        # Every exclusion rule must match a real route and remove a method.
        for rule in rules:
            hits = [
                path
                for path in raw_index
                if fnmatch.fnmatchcase(path, rule["path"])
            ]
            assert hits, rule["path"]
            requested = {method.upper() for method in rule["methods"]}
            assert any(requested & raw_index[path] for path in hits), rule["path"]
            for path in hits:
                assert not (requested & kept_index.get(path, set())), (
                    rule["path"],
                    path,
                )

        # Representative native routes outside every rule must survive.
        for path, method in (
            ("/api/v1/user", "POST"),
            ("/api/v1/auth/anonymous", "POST"),
            ("/api/v2/portfolio/performance", "GET"),
            ("/api/v1/market-data/:dataSource/:symbol", "POST"),
            ("/api/v1/health", "GET"),
        ):
            assert method in raw_index.get(path, set()), (path, method)
            assert method in kept_index.get(path, set()), (path, method)

        for path in (
            "/api/v1/auth/google",
            "/api/auth/google/callback",
            "/api/auth/oidc",
            "/api/auth/oidc/callback",
            "/api/v1/subscription/stripe/checkout-session",
            "/api/v1/data-providers/ghostfolio/asset-profile/:symbol",
            "/api/v2/data-providers/ghostfolio/status",
            "/api/v1/health/ai",
            "/api/v1/api-keys",
            "/api/v1/market-data/markets",
            "/api/v1/admin/demo-user/sync",
        ):
            assert path not in kept_index, path

        print(
            f"[通过] 导出筛除：{len(raw)} 条原生路由保留 {len(kept)} 条，"
            f"{len(rules)} 条规则全部命中并只移除指定方法。",
            flush=True,
        )

    def audit_schema_matches_database(self):
        schema = json.loads((self.work / "exports/schema.json").read_text())
        assert schema["website"] == "ghostfolio"
        assert schema["database"] == {"engine": "postgresql", "name": "website"}

        sql = (
            "select n.nspname, c.relname from pg_class c "
            "join pg_namespace n on n.oid = c.relnamespace "
            "where c.relkind in ('r','p') "
            "and n.nspname not in ('pg_catalog','information_schema') "
            "and n.nspname not like 'pg_toast%' "
            "and n.nspname not like 'pg_temp_%' order by 1,2"
        )
        live_tables = self.query_database(sql, "db-tables")
        exported_tables = sorted(
            (table["schema"], table["name"]) for table in schema["tables"]
        )
        assert [tuple(row) for row in live_tables] == exported_tables

        columns_sql = (
            "select c.relname, a.attname from pg_attribute a "
            "join pg_class c on c.oid = a.attrelid "
            "join pg_namespace n on n.oid = c.relnamespace "
            "where c.relkind in ('r','p') and n.nspname = 'public' "
            "and a.attnum > 0 and not a.attisdropped order by 1,2"
        )
        live_columns = {}
        for table, column in self.query_database(columns_sql, "db-columns"):
            live_columns.setdefault(table, set()).add(column)
        exported_columns = {
            table["name"]: {column["name"] for column in table["columns"]}
            for table in schema["tables"]
            if table["schema"] == "public"
        }
        assert exported_columns == live_columns

        assert {
            "User",
            "Account",
            "Order",
            "Tag",
            "Settings",
            "SymbolProfile",
        } <= set(exported_columns)
        print(
            f"[通过] 导出 schema 与运行库一致：{len(exported_tables)} 张表、"
            f"{sum(len(value) for value in exported_columns.values())} 个列。",
            flush=True,
        )

    def query_database(self, sql, label="database-query"):
        result = self.execute(
            "website/database",
            [
                "env",
                "PGPASSWORD=website",
                "psql",
                "-XAtq",
                "-F",
                "\t",
                "-h",
                "127.0.0.1",
                "-U",
                "website",
                "-d",
                "website",
                "-c",
                sql,
            ],
            label,
        )
        rows = Path(result["stdout"]).read_text().splitlines()
        return [tuple(row.split("\t")) for row in rows if row]

    def export_state(self, label):
        current = Path(
            self.execute(
                "website/target",
                ["readlink", "/var/lib/wcs-exports/current"],
                label + "-current",
            )["stdout"]
        ).read_text().strip()
        batches = Path(
            self.execute(
                "website/target",
                [
                    "sh",
                    "-c",
                    "ls -d /var/lib/wcs-exports/batch.* 2>/dev/null | wc -l",
                ],
                label + "-batches",
            )["stdout"]
        ).read_text().strip()
        return current, int(batches)

    def audit_export_failure_protection(self):
        # The staged batch is validated before the current pointer moves. A
        # failure after the route inventory (exit 23) must leave the previously
        # published package untouched.
        before = self.export_state("export-state-before-failure")
        self.execute(
            "website/target",
            [
                "env",
                "WCS_EXPORT_FAIL_AFTER_ROUTES=1",
                "sh",
                "/opt/wcs/export.sh",
            ],
            "export-failure",
            expected=1,
        )
        failed = json.loads(
            (self.output / "export-failure.json").read_text()
        )["data"]
        assert failed["process_exit_code"] == 23, failed
        assert self.export_state("export-state-after-failure") == before

        self.execute("website/target", ["sh", "/opt/wcs/export.sh"], "export-retry")
        after = self.export_state("export-state-after-retry")
        assert after[0] != before[0], (before, after)
        assert after[1] == before[1] + 1, (before, after)

        destination = self.work / "exports-retry"
        destination.mkdir()
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                "website/target",
                "/exports/.",
                str(destination),
            ],
            "copy-metadata-retry",
        )
        site = self.repo / "docker/websites" / self.site
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).read_bytes() == (
                site / "input" / name
            ).read_bytes()
        assert json.loads((destination / "endpoints.json").read_text())["endpoints"]
        assert json.loads((destination / "schema.json").read_text())["tables"]
        print(
            "[通过] 导出失败（退出 23）保留旧 current，重试发布新批次且初始文件仍逐字节一致。",
            flush=True,
        )


def after_business(scene):
    scene.check("exclusions")
    scene.check("frontend")


if __name__ == "__main__":
    GhostfolioScene(SCENE).run(after_business=after_business)
