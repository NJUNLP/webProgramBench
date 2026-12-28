"""FreeScout scene mechanics.

The shared :class:`tests.website_scene.WebsiteScene` helper assumes a
PostgreSQL dependency image and derives the resource pool from its ``SITES``
tuple. FreeScout shares the workspace borrowing table,
and verifies both native PDO and the generated shared SQLAlchemy runtime.
Source probes, isolation, recreate and reset reuse the common scene mechanics.
"""

import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))

from dotenv import dotenv_values
from wcs_cli import load_settings
from image_support import ensure_images
from wcs_recipe.yaml_io import dump_yaml, load_yaml
from website_scene import WebsiteScene

DEPENDENCY_IMAGES = ["postgres:16-bookworm"]
BUILD_SERVICES = ("target", "serena")


class FreeScoutScene(WebsiteScene):
    # ``wcs-exp`` pins a complete Docker inventory before acting. On a shared
    # machine another experiment that creates or removes a container while the
    # inventory is collected makes that observation incomplete. The command is
    # read-only with respect to the reservation, so retry a few times instead
    # of failing the acceptance run.
    EXP_ATTEMPTS = 4
    EXP_RETRY_CODE = "incomplete_docker_observation"
    EXP_RETRY_DELAY = 10

    def exp(self, args, label, expected=0):
        for attempt in range(1, self.EXP_ATTEMPTS + 1):
            try:
                return super().exp(args, label, expected)
            except RuntimeError:
                if attempt == self.EXP_ATTEMPTS or not self._transient(label):
                    raise
                print(
                    f"[重试] {label}: Docker 清单被并发实验打断，"
                    f"{self.EXP_RETRY_DELAY}s 后重试（{attempt}/{self.EXP_ATTEMPTS - 1}）",
                    flush=True,
                )
                time.sleep(self.EXP_RETRY_DELAY)

    def _transient(self, label):
        envelope = self.output / f"{label}.json"
        try:
            document = json.loads(envelope.read_text())
        except (OSError, ValueError):
            return False
        return any(
            error.get("code") == self.EXP_RETRY_CODE
            for error in document.get("errors") or []
        )

    def setup(self):
        if self.work.exists():
            raise RuntimeError(f"请先执行 uv run python {self.scene / 'reset.py'}")
        shared = self.repo / "docker/shared"
        build = self.repo / "docker/websites" / self.site / "compose.build.yaml"
        builds = [(shared / "compose.build.yaml", s) for s in ("coredns", "vnc")]
        builds += [
            (shared / "mailu/compose.build.yaml", s)
            for s in ("mail", "resolver", "admin", "imap", "smtp")
        ]
        builds += [(self.repo / "docker/ground/compose.build.yaml", "ground")]
        builds += [(build, s) for s in BUILD_SERVICES]
        proxy = dotenv_values(self.repo / ".env").get("WCS_PROXY_URL")
        native_proxy = (
            {
                k: proxy
                for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
            }
            if proxy
            else {}
        )
        with patch.dict(os.environ, native_proxy):
            ensure_images(self.scene, builds, pulls=DEPENDENCY_IMAGES)
        self.work.mkdir(parents=True)
        settings = load_settings(self.repo)
        # Share the allocator with formal experiments, as ODD Platform does.
        # Independent ledgers must not allocate from overlapping host pools.
        values = {k: v for k, v in settings.values.items() if k.startswith('WCS_RESOURCE_')}
        values['WCS_RESOURCE_STATE_DIR'] = str(settings.path('WCS_RESOURCE_STATE_DIR'))
        (self.work / '.env').write_text(''.join(f'{k}={v}\n' for k, v in values.items()))
        if proxy:
            with (self.work / ".env").open("a") as f:
                f.write(f"WCS_PROXY_URL={proxy}\n")
        source = self.repo / "experiments/testsuite" / self.site / "adapt.yaml"
        recipe = load_yaml(source)
        for group, fragments in recipe["projects"].items():
            recipe["projects"][group] = [
                str((source.parent / f).resolve()) for f in fragments
            ]
        recipe.pop("providers", None)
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
        self.exp(["up", str(self.experiment)], "up")

    def check(self, mode):
        super().check(mode)
        if mode in ("business", "persistent", "fresh"):
            self.database_check(mode)

    def export(self):
        super().export()
        # Exercise the same generated shared runtime used by golden and judge.
        sys.path.insert(0, str(self.repo))
        from AutoTestSuite.shared.lib_generate import generate
        from workflows.testsuite.static_analysis import database_configuration
        from wcs_cli.settings import invocation_settings

        token = invocation_settings.set(load_settings(self.work))
        try:
            database = database_configuration(self.experiment)
        finally:
            invocation_settings.reset(token)
        assert database == {'host':'database', 'port':5432, 'name':'website',
                            'user':'website', 'password':'website'}
        assert json.loads((self.work / 'exports/schema.json').read_text())['database']['engine'] == 'postgresql'
        generate(self.work / 'exports/endpoints.json', self.work / 'exports/schema.json',
                 self.experiment / 'workspace/AutoTestSuite', database=database)
        self.execute('ground/ground', ['env', 'PYTHONPATH=/workspace/AutoTestSuite', 'python3', '-c',
            "from pathlib import Path; from shared.lib_database import database_context; "
            "from sqlalchemy import select; "
            "\nwith database_context(Path('/workspace/AutoTestSuite/config.yaml')) as (conn, metadata):"
            "\n users=metadata.tables['users']; "
            "row=conn.execute(select(users.c.email, users.c.role).where(users.c.email=='owner@mail.test')).one(); "
            "assert row.email=='owner@mail.test' and row.role==2; "
            "print('SQLAlchemy PostgreSQL reflection and owner assertion passed')"], 'shared-postgres-assertion')

    def recreate(self):
        super().recreate()
        # Resetting only the website project must not touch this experiment's
        # Mail project, so the earlier business reply is still observable.
        self.check("mail")

    def isolation(self):
        super().isolation()
        # The second instance owns a separate Mail project; the first one
        # keeps the business reply after the second instance ran.
        self.check("mail")

    def database_check(self, mode):
        """Assert roles and persisted records through the application's PDO."""
        self.exp(
            [
                "copy",
                "in",
                str(self.experiment),
                "website/target",
                str(self.scene / "inputs/db_check.php"),
                "/tmp/db_check.php",
            ],
            f"copy-db-check-{mode}",
        )
        self.execute(
            "website/target", ["php", "/tmp/db_check.php", mode], f"db-{mode}"
        )
