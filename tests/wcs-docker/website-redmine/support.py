"""Redmine scene mechanics.

Everything this scene creates (experiment, allocations, logs, exports and
evidence) lives under ``tests/wcs-docker/website-redmine/output``. The public
helpers in ``tests/`` are used where they are generic; the site-specific
decisions are declared here instead of being inherited from
``WebsiteScene``:

* build services: shared coredns/vnc/mailu/ground, Redmine ``target`` and
  ``serena`` (no api, no redis, no worker);
* dependency image: ``postgres:17-bookworm`` (Redmine 7 deployment is
  PostgreSQL 17, not the PostgreSQL 16 used by older sites);
* export selector: ``website/target`` through the
  ``io.webclonesuite.export-inputs`` label;
* resource pool and global ledger: inherited from the repository .env;
"""

import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from docker.errors import NotFound
from wcs_recipe.yaml_io import dump_yaml, load_yaml
from wcs_resource_manager.connection import docker_connection

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
# The workflow supervisor owns files directly under output/ (batch status and
# reports). Scene artifacts therefore live in their own subdirectory so reset
# never deletes supervisor state.
OUTPUT = SCENE / "output" / "scene"
WORK = OUTPUT / "run"
EXPERIMENT = WORK / "experiment"
SITE = REPO / "docker/websites/redmine"

# Explicit site declarations; nothing here is inherited from WebsiteScene.
BUILD_SERVICES = (
    (REPO / "docker/shared/compose.build.yaml", "coredns"),
    (REPO / "docker/shared/compose.build.yaml", "vnc"),
    *(
        (REPO / "docker/shared/mailu/compose.build.yaml", service)
        for service in ("mail", "resolver", "admin", "imap", "smtp")
    ),
    (REPO / "docker/ground/compose.build.yaml", "ground"),
    (SITE / "compose.build.yaml", "target"),
    (SITE / "compose.build.yaml", "serena"),
)
DEPENDENCY_IMAGES = ("postgres:17-bookworm",)
EXPORT_SELECTOR = "website/target"
DATABASE = {
    "engine": "postgresql",
    "image": "postgres:17-bookworm",
    "name": "website",
    "user": "website",
    "port": 5432,
}
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import workspace_settings, write_workspace_settings

_SETTINGS = workspace_settings(REPO)
RESOURCE_POOL = {
    "ipv4": _SETTINGS.get("WCS_RESOURCE_IPV4_POOLS", ""),
    "host_ports": _SETTINGS.get("WCS_RESOURCE_HOST_PORT_RANGES", ""),
    "subnet_prefix": _SETTINGS.get("WCS_RESOURCE_DEFAULT_SUBNET_PREFIX", ""),
}
BUSINESS_CAPABILITIES = (
    "administrator login without lockout on a wrong password",
    "project/issue/journal/wiki/news/document/forum/time entry",
    "PNG/PDF/DOCX attachments with native previews",
    "public registration -> administrator activation -> member login",
    "Reporter vs Manager permission difference",
    "Mailu SMTP and password-reset HTTP token flow",
    "native JSON representation boundary",
    "excluded UI entries and backend 403 gates",
)

sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images  # noqa: E402

LIVE_EVENTS = {}


TRANSIENT_OBSERVATION = "incomplete_docker_observation"
# The daemon hosts many parallel adaptations; every Docker inventory snapshot can
# lose a container removed by another experiment. Use a slightly larger bounded
# retry budget so a single noisy neighbour does not abort a scene operation.
CLI_ATTEMPTS = 10


def _transient_document(document):
    """True when the CLI refused to start because of a Docker inventory race."""
    return document.get("status") == "error" and any(
        entry.get("code") == TRANSIENT_OBSERVATION
        for entry in document.get("errors") or []
    )


def cli(module, arguments, label, expected=0):
    """Run one WCS command, retrying only the transient Docker observation.

    This scene shares the Docker daemon with other sites' experiments. A
    container, network or volume that disappears between the resource
    manager's list and inspect calls makes the CLI report
    ``incomplete_docker_observation`` before any operation starts, so replaying
    the same command is safe. Real failures (including the deliberately
    injected export failures) are still surfaced on the first attempt.

    The retry must inspect the result document even when ``expected`` is 1:
    the command under test intentionally exits non-zero, and a transient
    observation error also has status ``error`` with exit code 1. Accepting it
    as the injected failure would hide a command that never ran.
    """
    for attempt in range(CLI_ATTEMPTS):
        try:
            document = _cli_once(module, arguments, label, expected)
        except RuntimeError:
            result_file = OUTPUT / f"{label}.json"
            try:
                document = json.loads(result_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise
            if not _transient_document(document):
                raise
            if attempt + 1 >= CLI_ATTEMPTS:
                raise
        else:
            if not _transient_document(document):
                return document
            if attempt + 1 >= CLI_ATTEMPTS:
                raise RuntimeError(
                    f"{label}: incomplete Docker observation persisted for "
                    f"{CLI_ATTEMPTS} attempts"
                )
        print(
            f"[重试] {label}: incomplete Docker observation；"
            f"第 {attempt + 2}/{CLI_ATTEMPTS} 次",
            flush=True,
        )
        time.sleep(2)


def _cli_once(module, arguments, label, expected=0):
    """Execute one WCS command once with human, JSON and event outputs.

    The events file is polled while the process runs so real-time visibility is
    observed rather than inferred after the fact.
    """
    command = module.split(".")[0].replace("_", "-")
    OUTPUT.mkdir(exist_ok=True)
    destination = OUTPUT / f"{label}.json"
    events = OUTPUT / f"{label}.events.jsonl"
    stdout_path = OUTPUT / f"{label}.stdout"
    stderr_path = OUTPUT / f"{label}.stderr"
    for path in (destination, events, stdout_path, stderr_path):
        if path.exists():
            path.unlink()
    options = ["-o", "human", "-o", f"json={destination}", "-o", f"event={events}"]
    split = arguments.index("--") if "--" in arguments else len(arguments)
    combined = [*arguments[:split], *options, *arguments[split:]]
    print(f"\n[人工输出] {command} " + " ".join(combined), flush=True)
    env = dict(
        os.environ, TMPDIR=str(OUTPUT / "tmp"), PYTHONDONTWRITEBYTECODE="1"
    )
    (OUTPUT / "tmp").mkdir(parents=True, exist_ok=True)
    with stdout_path.open("w") as stdout, stderr_path.open("w") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-m", module, *combined],
            cwd=WORK,
            env=env,
            stdout=stdout,
            stderr=stderr,
            text=True,
        )
        live = False
        while process.poll() is None:
            if events.exists() and events.stat().st_size:
                live = True
            time.sleep(0.05)
        code = process.wait()
    stdout = stdout_path.read_text(encoding="utf-8")
    stderr = stderr_path.read_text(encoding="utf-8")
    if stdout:
        print(stdout, end="", flush=True)
    if stderr:
        print(stderr, end="", file=sys.stderr, flush=True)
    if code != expected:
        raise RuntimeError(
            f"{label}: expected exit {expected}, got {code}\n{stdout}\n{stderr}"
        )
    document = json.loads(destination.read_text(encoding="utf-8"))
    command_id = (
        ".".join(arguments[:2])
        if module == "wcs_resource_manager"
        or module == "wcs_exp"
        and arguments[0] in ("copy", "container", "files")
        else arguments[0]
    )
    if module == "wcs_exp" and arguments[0] in ("workflow", "prefect"):
        command_id = ".".join(
            arguments[:3] if arguments[0] == "prefect" else arguments[:2]
        )
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != 2
        or document.get("command") != command_id
    ):
        raise RuntimeError(f"{label}: invalid JSON result envelope")
    statuses = {
        0: {"ok", "partial"},
        3: {"conflict"},
        1: {"error"},
        2: {"error"},
        130: {"error"},
    }
    if document.get("status") not in statuses[expected]:
        raise RuntimeError(f"{label}: unexpected JSON status {document.get('status')!r}")
    if (
        not isinstance(document.get("warnings"), list)
        or not isinstance(document.get("errors"), list)
        or not isinstance(document.get("generated_at"), str)
    ):
        raise RuntimeError(f"{label}: incomplete JSON result envelope")
    if expected in (0, 3) and (
        not isinstance(document.get("data"), dict) or document["errors"]
    ):
        raise RuntimeError(f"{label}: expected result data without errors")
    rows = [
        json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()
    ]
    assert rows and rows[-1]["type"] == "wcs.command.finished"
    assert rows[-1]["data"] == {"exit_code": expected, "result": document}
    LIVE_EVENTS[label] = live
    print(
        f"[JSON/event 校验] {command_id}: status={document['status']}，退出码={expected}；"
        f"运行中事件可见={live}，结果与事件已保存。",
        flush=True,
    )
    return document


def exp(arguments, label, expected=0):
    return cli("wcs_exp", arguments, label, expected)["data"]


def execute(service, argv, label, expected=0):
    try:
        data = exp(["exec", str(EXPERIMENT), service, "--", *argv], label, expected)
    except RuntimeError:
        failed = OUTPUT / f"{label}.json"
        if failed.exists():
            result = json.loads(failed.read_text()).get("data") or {}
            for key in ("stdout", "stderr"):
                if result.get(key) and Path(result[key]).exists():
                    print(Path(result[key]).read_text(), end="", flush=True)
        raise
    for key in ("stdout", "stderr"):
        if data.get(key):
            print(Path(data[key]).read_text(), end="", flush=True)
    return data


def snapshot():
    """Record the host-wide inventory without inspecting every object.

    ``ContainerCollection.list`` inspects each container returned by the
    daemon; this scene shares the host with many other experiments, and a
    container removed between the list and inspect calls makes docker-py raise
    a 404 that would abort setup. The raw list endpoints return the identifiers
    in a single call and are safe against that race.
    """
    with closing(docker_connection().client()) as client:
        api = client.api
        volumes = (api.volumes() or {}).get("Volumes") or []
        return {
            "containers": sorted(item["Id"] for item in api.containers(all=True)),
            "networks": sorted(item["Id"] for item in api.networks()),
            "volumes": sorted(item["Name"] for item in volumes),
        }


def setup():
    if WORK.exists():
        raise RuntimeError(f"请先运行 {SCENE / 'reset.py'}")
    ensure_images(SCENE, BUILD_SERVICES, pulls=DEPENDENCY_IMAGES)
    # image_support writes <scene>/output/build-*.log because it is shared with
    # scenes whose whole output/ belongs to them. This scene reserves output/
    # for the workflow supervisor, so move the image build logs into the scene
    # artifact directory where reset and the README expect them.
    build_logs = sorted((SCENE / "output").glob("build-*.log"))
    if build_logs:
        build_dir = OUTPUT / "build"
        build_dir.mkdir(parents=True, exist_ok=True)
        for log in build_logs:
            shutil.move(str(log), str(build_dir / log.name))
    WORK.mkdir(parents=True)
    # tests/source_support.py writes its source manifest under
    # <scene>/output/run and does not create the directory itself.
    (SCENE / "output/run").mkdir(parents=True, exist_ok=True)
    write_workspace_settings(REPO, WORK)
    (WORK / "baseline.json").write_text(json.dumps(snapshot(), indent=2))

    source = REPO / "experiments/testsuite/redmine/adapt.yaml"
    recipe = load_yaml(source)
    for group, fragments in recipe["projects"].items():
        recipe["projects"][group] = [
            str((source.parent / fragment).resolve()) for fragment in fragments
        ]
    recipe.pop("providers", None)
    host = WORK / "host.compose.yaml"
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
    prepared = WORK / "experiment.yaml"
    prepared.write_text(dump_yaml(recipe))
    cli(
        "wcs_recipe.cli",
        ["assemble", str(prepared), "-dest", str(WORK / "assembled")],
        "assemble",
    )
    cli(
        "wcs_resource_manager",
        ["compose", "render", str(WORK / "assembled"), "-dest", str(EXPERIMENT)],
        "render",
    )
    exp(["up", str(EXPERIMENT)], "up")
    return recipe


def projects():
    return json.loads((OUTPUT / "render.json").read_text())["data"]["projects"]


def logs():
    documents = []
    for path in sorted(OUTPUT.glob("render*.json")):
        data = json.loads(path.read_text()).get("data")
        if data:
            documents.append(data)
    if not documents:
        return
    folder = OUTPUT / "containers"
    folder.mkdir(exist_ok=True)
    with closing(docker_connection().client()) as client:
        seen = set()
        for data in documents:
            for project in data["projects"]:
                try:
                    containers = client.containers.list(
                        all=True,
                        filters={"label": f"com.docker.compose.project={project['name']}"},
                    )
                except NotFound:
                    continue
                for container in containers:
                    if container.name in seen:
                        continue
                    seen.add(container.name)
                    try:
                        payload = container.logs(timestamps=True)
                    except NotFound:
                        continue
                    (folder / f"{container.name}.log").write_bytes(payload)


def recreate():
    """Reset only the website project; all other projects must stay intact."""
    print(
        "[测试] 只对 website 执行 docker compose down -v；Serena、ground、DNS、邮件和 Hub 必须保持原实例。",
        flush=True,
    )
    execute(
        "analysis/serena",
        [
            "sh",
            "-c",
            "printf retained > /var/lib/wcs/serena/wcs-reset-marker",
        ],
        "analysis-write-reset-marker",
    )
    execute(
        "website/target",
        [
            "sh",
            "-c",
            "touch /exports/wcs-reset-marker /usr/src/redmine/files/wcs-reset-marker",
        ],
        "write-reset-markers",
    )
    logs()
    retained = [p for p in projects() if p["group"] != "website"]

    def retained_state(client):
        state = {}
        for project in retained:
            for container in client.containers.list(
                filters={"label": f"com.docker.compose.project={project['name']}"}
            ):
                state[container.name] = {
                    "id": container.id,
                    "started_at": container.attrs["State"]["StartedAt"],
                    "restarts": container.attrs["RestartCount"],
                }
        return state

    with closing(docker_connection().client()) as client:
        before = retained_state(client)
        hub = load_yaml(EXPERIMENT / "infra.compose.yaml")["networks"]["hub"]["name"]
        hub_id = client.networks.get(hub).id
    for project in [p for p in projects() if p["group"] == "website"]:
        command = [
            "docker",
            "compose",
            "-f",
            str(EXPERIMENT / f"{project['group']}.compose.yaml"),
            "down",
            "-v",
        ]
        print("[Docker] " + " ".join(command), flush=True)
        result = subprocess.run(
            command,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        (OUTPUT / f"down-volumes-{project['group']}.log").write_text(result.stdout)
        print(result.stdout, end="", flush=True)
        result.check_returncode()
        with closing(docker_connection().client()) as client:
            assert not client.volumes.list(
                filters={"label": f"com.docker.compose.project={project['name']}"}
            )
    exp(["up", str(EXPERIMENT)], "recreate-up")
    execute(
        "analysis/serena",
        [
            "sh",
            "-c",
            "test \"$(cat /var/lib/wcs/serena/wcs-reset-marker)\" = retained && echo 'Serena cache retained'",
        ],
        "analysis-cache-retained",
    )
    with closing(docker_connection().client()) as client:
        after = retained_state(client)
        assert before == after, "网站重置不得重启或重建其他 project"
        assert client.networks.get(hub).id == hub_id
    (OUTPUT / "partial-reset.json").write_text(
        json.dumps({"before": before, "after": after, "hub_id": hub_id}, indent=2)
    )
    execute(
        "website/target",
        [
            "sh",
            "-c",
            "test ! -e /exports/wcs-reset-marker && test ! -e /usr/src/redmine/files/wcs-reset-marker && echo 'website volumes and exports were reset'",
        ],
        "reset-files",
    )
    print(
        "[通过] website 数据已重置；Serena、ground、CoreDNS、邮件及 Hub 的实例均未改变。",
        flush=True,
    )
