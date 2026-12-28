"""Crater scene mechanics; artifacts and resources belong to this workspace.

The shared :class:`tests.website_scene.WebsiteScene` helper does not register
Crater: its ``SITES`` tuple drives the resource pool, its image list only knows
target/serena, and it exports from ``website/target``. Crater needs target +
api + serena builds, PostgreSQL 16, export from ``website/api`` (Laravel and
``artisan`` are not part of the nginx target image), and its own resource pool
(10.250.0.0/16, ports 65000-65535). This module declares those choices locally
instead of changing the shared harness.

Beyond the base class this module verifies:
* the application storage marker after stop/up and after a volume rebuild;
* the complete export package in the application container, including the
  framework route registry and PostgreSQL catalog cross-check, plus the
  in-container failure-injection test;
* the invoice PDF streamed by the application can be parsed with poppler and
  that the media row still points at the private local disk.
"""

import hashlib
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from wcs_recipe.yaml_io import dump_yaml, load_yaml

from image_support import ensure_images
from website_scene import WebsiteScene

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
WEBSITE = REPO / "docker/websites/crater"
INPUTS = WEBSITE / "input"

# Explicit site declaration used by test.py.
BUILD_SERVICES = ("target", "api", "serena")
DEPENDENCY_IMAGES = ("postgres:16-bookworm",)
EXPORT_SERVICE = "website/api"
DATABASE = "postgresql-16"
RESOURCE_POOL = "10.250.0.0/16"
HOST_PORT_RANGE = "65000-65535"
BUSINESS_CAPABILITIES = (
    "sanctum-stateful-and-bearer-login",
    "company-scoped-super-admin-and-owner",
    "customers-items-invoices-payments-and-pdf",
    "invoice-and-password-reset-mail",
    "scheduler-recurring-invoices",
    "excluded-admin-ui-and-retained-shared-pages",
)


class CraterScene(WebsiteScene):
    # On this shared host other experiments start and stop containers while
    # WCS enumerates the daemon. The resulting
    # ``incomplete_docker_observation`` is raised before the requested command
    # runs, so retrying the same invocation is safe and cannot duplicate
    # business writes. Bounded retries keep a genuine daemon problem visible.
    TRANSIENT_DOCKER_ERROR = "incomplete_docker_observation"
    TRANSIENT_ATTEMPTS = 6

    def cli(self, module, args, label, expected=0):
        for attempt in range(1, self.TRANSIENT_ATTEMPTS + 1):
            try:
                return super().cli(module, args, label, expected)
            except RuntimeError as exc:
                if (
                    self.TRANSIENT_DOCKER_ERROR not in str(exc)
                    or attempt == self.TRANSIENT_ATTEMPTS
                ):
                    raise
                delay = min(2 * attempt, 10)
                print(
                    f"[重试] {label}: 宿主 Docker 观测瞬时失败"
                    f"（{attempt}/{self.TRANSIENT_ATTEMPTS}），{delay}s 后重试。",
                    flush=True,
                )
                time.sleep(delay)

    def setup(self):
        """Build missing product images, render and start the adapt experiment."""
        if self.work.exists():
            raise RuntimeError(f"请先执行 uv run python {self.scene / 'reset.py'}")
        print(
            f"[本站声明] {self.site}: 构建服务={'/'.join(BUILD_SERVICES)}；"
            f"依赖镜像={','.join(DEPENDENCY_IMAGES)}；导出={EXPORT_SERVICE}；"
            f"数据库={DATABASE}；资源池={RESOURCE_POOL}/{HOST_PORT_RANGE}；"
            "业务能力=" + ",".join(BUSINESS_CAPABILITIES) + "。",
            flush=True,
        )
        shared = REPO / "docker/shared"
        builds = [
            (shared / "compose.build.yaml", service)
            for service in ("coredns", "vnc")
        ]
        builds += [
            (shared / "mailu/compose.build.yaml", service)
            for service in ("mail", "resolver", "admin", "imap", "smtp")
        ]
        builds += [(REPO / "docker/ground/compose.build.yaml", "ground")]
        builds += [
            (WEBSITE / "compose.build.yaml", service) for service in BUILD_SERVICES
        ]
        proxy = dotenv_values(REPO / ".env").get("WCS_PROXY_URL")
        native_proxy = (
            {
                key: proxy
                for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
            }
            if proxy
            else {}
        )
        with patch.dict(os.environ, native_proxy):
            ensure_images(self.scene, builds, pulls=list(DEPENDENCY_IMAGES))
        self.work.mkdir(parents=True)
        (self.work / ".env").write_text(
            f"WCS_RESOURCE_STATE_DIR=./state\n"
            f"WCS_RESOURCE_IPV4_POOLS={RESOURCE_POOL}\n"
            f"WCS_RESOURCE_HOST_PORT_RANGES={HOST_PORT_RANGE}\n"
            f"WCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n"
        )
        if proxy:
            with (self.work / ".env").open("a") as f:
                f.write(f"WCS_PROXY_URL={proxy}\n")
        source = REPO / "experiments/testsuite" / self.site / "adapt.yaml"
        recipe = load_yaml(source)
        for group, fragments in recipe["projects"].items():
            recipe["projects"][group] = [
                str((source.parent / fragment).resolve()) for fragment in fragments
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
        if mode in ("persistent", "fresh"):
            # The application gate reads this file from the shared storage
            # volume; assert it survives stop/up and is recreated with the
            # volume after `down -v`.
            result = self.execute(
                "website/api",
                [
                    "sh",
                    "-c",
                    "test -f /var/www/storage/app/database_created "
                    "&& echo marker-present",
                ],
                f"{mode}-marker",
            )
            assert "marker-present" in Path(result["stdout"]).read_text()

    def export(self):
        service = EXPORT_SERVICE
        self.execute(service, ["sh", "/opt/wcs/export.sh"], "export-metadata")

        for name in ("audit.php", "audit.py"):
            self.exp(
                [
                    "copy",
                    "in",
                    str(self.experiment),
                    service,
                    str(SCENE / "inputs" / name),
                    "/tmp/" + name,
                ],
                "copy-" + name,
            )
        # The audit cross-checks the framework route registry and the PostgreSQL
        # catalog, then injects WCS_EXPORT_FAIL_AFTER_ROUTES=1 and retries.
        self.execute(service, ["python3", "/tmp/audit.py"], "audit-metadata")

        destination = self.work / "exports"
        destination.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                service,
                "/exports/.",
                str(destination),
            ],
            "copy-metadata",
        )

        for name in (
            "endpoints.json",
            "endpoints.raw.json",
            "schema.json",
            "routes.native.json",
            "native-generation.log",
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).exists(), name
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (destination / name).read_bytes() == (INPUTS / name).read_bytes()
            assert (destination / name).stat().st_size > 0, name
        assert json.loads((destination / "endpoints.json").read_text())["endpoints"]
        assert json.loads((destination / "schema.json").read_text())["tables"]

        # A failed copy out must not replace the consumer package, and a retry
        # must reproduce the same bytes.
        def hashes(folder):
            return {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in folder.iterdir()
                if path.is_file()
            }

        before = hashes(destination)
        failed = self.work / "failed-copy"
        failed.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                service,
                "/nonexistent-wcs-export/.",
                str(failed),
            ],
            "copy-failure",
            expected=1,
        )
        assert hashes(destination) == before
        retry = self.work / "exports-retry"
        retry.mkdir(exist_ok=True)
        self.exp(
            [
                "copy",
                "out",
                str(self.experiment),
                service,
                "/exports/.",
                str(retry),
            ],
            "copy-retry",
        )
        assert hashes(retry) == before
        print(
            "[通过] 导出五件套/原生审计文件与三份初始 JSON 一致；容器内失败注入"
            "保留上一批次，重试成功；copy out 失败不影响已交付包。",
            flush=True,
        )


def verify_pdf(scene):
    """Fetch the business PDF evidence and parse it with poppler in the api."""
    results = scene.output / "results"
    results.mkdir(parents=True, exist_ok=True)
    scene.exp(
        [
            "copy",
            "out",
            str(scene.experiment),
            "ground/ground",
            "/workspace/results/.",
            str(results),
        ],
        "copy-results",
    )
    business = json.loads((results / "business.json").read_text())
    invoice_number = business["invoice_number"]
    pdf = results / "invoice.pdf"
    data = pdf.read_bytes()
    assert data.startswith(b"%PDF-1.7"), data[:16]
    assert len(data) > 1000

    scene.exp(
        [
            "copy",
            "in",
            str(scene.experiment),
            "website/api",
            str(pdf),
            "/tmp/wcs-invoice.pdf",
        ],
        "copy-invoice-pdf",
    )
    result = scene.execute(
        "website/api", ["pdftotext", "/tmp/wcs-invoice.pdf", "-"], "pdf-text"
    )
    text = Path(result["stdout"]).read_text()
    for token in ("200.00", "20.00", "220.00", "10%"):
        assert token in text, (token, text[:2000])
    (results / "invoice.txt").write_text(text)

    result = scene.execute(
        "website/api",
        [
            "sh",
            "-c",
            "find /var/www/storage/app/Invoices -type f "
            f"-name '{invoice_number}.pdf' -print",
        ],
        "pdf-media-file",
    )
    location = Path(result["stdout"]).read_text().strip()
    assert location.startswith("/var/www/storage/app/Invoices/"), location
    assert location.endswith(".pdf"), location
    scene.execute("website/api", ["test", "-f", location], "pdf-media-exists")
    print(
        "[通过] 发票 PDF 为 %PDF-1.7，pdftotext 得到 200.00/20.00/220.00/10%，"
        "local_private 媒体文件存在。",
        flush=True,
    )
