"""Recipe and native Compose integration; no Docker daemon, builds or containers."""

import json
import subprocess
from pathlib import Path

import pytest

from wcs_recipe import RecipeError, assemble_experiment, export_assembly
from wcs_recipe import cli
from wcs_recipe.yaml_io import dump_yaml, load_yaml


HERE = Path(__file__).parent


@pytest.fixture(scope="module", autouse=True)
def compose_cli():
    try:
        result = subprocess.run(["docker", "compose", "version"], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("Docker Compose CLI is unavailable")
    if result.returncode:
        pytest.skip("Docker Compose CLI is unavailable")


def recipe(tmp_path, fragments, *, variables=None):
    projects = {}
    for group, values in fragments.items():
        projects[group] = []
        for index, value in enumerate(values):
            path = tmp_path / group / f"{index}.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value if isinstance(value, str) else dump_yaml(value), encoding="utf-8")
            projects[group].append(str(path.relative_to(tmp_path)))
    source = tmp_path / "experiment.yaml"
    source.write_text(dump_yaml({"projects": projects, **({"variables": variables} if variables is not None else {})}), encoding="utf-8")
    return source


def test_named_bind_remains_deferred_through_native_compose(tmp_path):
    source = recipe(tmp_path, {"ground": [{"services": {"ground": {
        "image": "busybox:1.36", "volumes": [{"type": "bind", "source": "{{ auto:workspace }}", "target": "/workspace"}],
    }}}]})
    assembled = assemble_experiment(source)
    assert assembled.projects["ground"]["services"]["ground"]["volumes"][0]["source"] == "{{ auto:workspace }}"
    assert assembled.automatic_resources[0]["kind"] == "bind_path"
    assert assembled.automatic_resources[0]["constraint"] == "workspace"


def test_realistic_inference_topology_and_export(tmp_path, monkeypatch):
    # A daemon cannot be contacted at this endpoint; config must still work.
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent-wcs-recipe-daemon.sock")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "must-not-be-used")
    monkeypatch.chdir(tmp_path)
    assembly = assemble_experiment(HERE / "agent-inference.yaml")
    assert set(assembly.projects) == {"infrastructure", "website", "mailu"}
    infra = assembly.projects["infrastructure"]
    assert set(infra["services"]) == {"agent", "coredns", "mitmproxy", "postgres-agent"}
    assert infra["services"]["agent"]["network_mode"] == "service:mitmproxy"
    assert infra["services"]["agent"]["environment"]["AGENT_MODEL"] == "gpt-5.6-sol"
    assert infra["services"]["agent"]["environment"]["PGPASSWORD"] == "example-agent-password"
    assert assembly.projects["website"]["services"]["target"]["environment"]["MAILER_URL"] == "smtp://mail.test:25"
    assert "webmail" not in assembly.projects["mailu"]["services"]
    assert "name" not in infra
    assert all("name" not in model for model in assembly.projects.values())
    assert all(not key.startswith("x-") for model in assembly.projects.values() for key in model)
    assert len(assembly.automatic_resources) == 27
    assert {a["kind"] for a in assembly.automatic_resources} == {"gateway", "network_name", "subnet", "ipv4_address", "host_port", "bind_path"}
    external_name = assembly.projects["website"]["networks"]["experiment"]["name"]
    assert external_name == "{{ ref:infrastructure#/networks/experiment/name }}"
    assert sum(not r["deferred"] for r in assembly.references) == 3
    assert any(r["deferred"] for r in assembly.references)
    for model in assembly.projects.values():
        for service in model.get("services", {}).values():
            for mount in service.get("volumes", []):
                if mount["type"] == "bind" and not mount["source"].startswith("{{"):
                    assert Path(mount["source"]).is_absolute()
                    assert Path(mount["source"]).exists()
    assert "$$(cat" in infra["services"]["mitmproxy"]["healthcheck"]["test"][1]
    destination = tmp_path / "assembled"
    files = export_assembly(assembly, destination)
    assert (destination / "experiment.yaml").read_bytes() == (HERE / "agent-inference.yaml").read_bytes()
    assert set(p.name for p in destination.iterdir()) == {"experiment.yaml", "infrastructure.compose.yaml", "website.compose.yaml", "mailu.compose.yaml"}
    assert all(load_yaml(path) == assembly.projects[group] for group, path in files.items())
    before = {group: path.read_text() for group, path in files.items()}
    with pytest.raises(RecipeError, match="already exists"):
        export_assembly(assembly, destination)
    assert {group: path.read_text() for group, path in files.items()} == before


def test_business_fields_are_opaque_and_do_not_consume_variables(tmp_path):
    source = recipe(tmp_path, {"app": [{"services": {"web": {"image": "busybox:1.36"}}}]})
    baseline = assemble_experiment(source).projects
    data = load_yaml(source)
    data["providers"] = {"gateway": {"uninterpreted": "{{ not-a-compose-template }}"}}
    data["business"] = {"description": "$NOT_A_COMPOSE_VARIABLE"}
    source.write_text(dump_yaml(data))
    assembly = assemble_experiment(source)
    assert assembly.projects == baseline
    export_assembly(assembly, tmp_path / "assembled")
    assert (tmp_path / "assembled/experiment.yaml").read_bytes() == source.read_bytes()
    data["variables"] = {"gateway": "unused"}
    source.write_text(dump_yaml(data))
    with pytest.raises(RecipeError, match="unused variables"):
        assemble_experiment(source)


def test_runtime_user_remains_pending_until_render(tmp_path):
    source = recipe(tmp_path, {"ground": [{"services": {"worker": {
        "image": "busybox:1.36", "user": "{{ auto }}",
    }}}]})
    assembly = assemble_experiment(source)
    assert assembly.projects["ground"]["services"]["worker"]["user"] == "{{ auto }}"
    assert assembly.automatic_resources[0]["kind"] == "runtime_user"


def test_native_merge_tags_paths_and_only_final_auto_requests(tmp_path):
    source = recipe(tmp_path, {"app": [
        """services:
  web:
    image: busybox:1.36
    command: [sleep, '60']
    environment: {FIRST: base, OVERRIDE: before}
    ports:
      - {target: 80, published: '{{ auto }}', host_ip: 127.0.0.1}
    volumes:
      - ./base:/data:ro
      - ./other:/other:ro
""",
        """services:
  web:
    command: [sleep, '90']
    environment:
      OVERRIDE: after
      ADDED: patch
      FIRST: !reset null
    ports: !override
      - {target: 80, published: '49001', host_ip: 127.0.0.1}
    volumes:
      - ./replacement:/data:ro
""",
    ]})
    # Fragments live in different directories. Each bind belongs to its author,
    # even though native multi-file Compose uses the first file as its path base.
    patch_dir = tmp_path / "patch"
    patch_dir.mkdir()
    (tmp_path / "app" / "1.yaml").rename(patch_dir / "1.yaml")
    experiment = load_yaml(source)
    experiment["projects"]["app"][1] = "patch/1.yaml"
    source.write_text(dump_yaml(experiment))
    assembly = assemble_experiment(source)
    web = assembly.projects["app"]["services"]["web"]
    assert web["command"] == ["sleep", "90"]
    assert web["environment"] == {"OVERRIDE": "after", "ADDED": "patch"}
    assert len(web["ports"]) == 1 and web["ports"][0]["published"] == "49001"
    assert len(web["volumes"]) == 2
    paths = {m["target"]: m["source"] for m in web["volumes"]}
    assert paths["/data"] == str(tmp_path / "patch" / "replacement")
    assert paths["/other"] == str(tmp_path / "app" / "other")
    assert assembly.automatic_resources == []


def test_service_override_keeps_native_semantics_and_rebases_paths(tmp_path):
    source = recipe(tmp_path, {"app": [
        """services:
  web:
    image: busybox:1.36
    command: [sleep, '60']
    volumes: [{type: bind, source: ./old, target: /old}]
""",
        """services:
  web: !override
    image: busybox:1.36
    volumes: [{type: bind, source: ./new, target: /new, read_only: true}]
""",
    ]})
    web = assemble_experiment(source).projects["app"]["services"]["web"]
    assert "command" not in web
    assert len(web["volumes"]) == 1
    assert web["volumes"][0]["source"] == str(tmp_path / "app" / "new")


def test_references_across_projects_preserve_types_and_json_pointer_escapes(tmp_path):
    source = recipe(tmp_path, {
        "source": [{"services": {"web": {"image": "busybox:1.36", "privileged": False, "command": ["sleep", "60"], "labels": {"a/b~c": "chosen"}}}}],
        "middle": [{"services": {"web": {"image": "{{ ref:source#/services/web/image }}"}}}],
        "consumer": [{"services": {"web": {
            "image": "{{ ref:middle#/services/web/image }}",
            "command": "{{ ref:source#/services/web/command }}",
            "privileged": "{{ ref:source#/services/web/privileged }}",
            "environment": {"LABEL": "{{ ref:source#/services/web/labels/a~1b~0c }}"},
        }}}],
    })
    assembly = assemble_experiment(source)
    web = assembly.projects["consumer"]["services"]["web"]
    assert web["image"] == "busybox:1.36"
    assert web["command"] == ["sleep", "60"]
    assert web["privileged"] is False
    assert web["environment"]["LABEL"] == "chosen"
    assert all(not ref["deferred"] for ref in assembly.references)


def test_deferred_reference_chains_do_not_duplicate_auto_requests(tmp_path):
    source = recipe(tmp_path, {
        "owner": [{"services": {"web": {"image": "busybox:1.36"}}, "networks": {"n": {"name": "{{ auto }}"}}}],
        "middle": [{"services": {"web": {"image": "busybox:1.36"}}, "networks": {"n": {"external": True, "name": "{{ ref:owner#/networks/n/name }}"}}}],
        "consumer": [{"services": {"web": {"image": "busybox:1.36"}}, "networks": {"n": {"external": True, "name": "{{ ref:middle#/networks/n/name }}"}}}],
    })
    assembly = assemble_experiment(source)
    assert len(assembly.automatic_resources) == 1
    assert assembly.projects["consumer"]["networks"]["n"]["name"] == "{{ ref:middle#/networks/n/name }}"
    assert all(ref["deferred"] for ref in assembly.references)


def test_references_to_environment_after_multiple_fragments(tmp_path):
    source = recipe(tmp_path, {
        "source": [
            {"services": {"web": {"image": "busybox:1.36", "environment": {"VALUE": "before"}}}},
            {"services": {"web": {"environment": {"VALUE": "after"}}}},
        ],
        "consumer": [
            {"services": {"web": {"image": "busybox:1.36", "environment": {"COPY": "{{ ref:source#/services/web/environment/VALUE }}"}}}},
            {"services": {"web": {"environment": {"EXTRA": "literal"}}}},
        ],
    })
    assembly = assemble_experiment(source)
    assert assembly.projects["consumer"]["services"]["web"]["environment"] == {"COPY": "after", "EXTRA": "literal"}


def test_manual_values_and_paths_have_the_correct_source_directory(tmp_path):
    source = recipe(tmp_path, {"app": [{
        "services": {"web": {
            "image": "busybox:1.36", "privileged": "{{ var:privileged }}",
            "command": "{{ var:command }}",
            "volumes": [
                {"type": "bind", "source": "./literal", "target": "/literal", "read_only": True},
                {"type": "bind", "source": "{{ var:data }}", "target": "/data"},
            ],
        }},
        "configs": {"local": {"file": "./config.txt"}},
        "secrets": {"manual": {"file": "{{ var:secret }}"}},
    }]}, variables={"privileged": False, "command": ["sleep", "60"], "data": "./output", "secret": "./secret.txt"})
    assembly = assemble_experiment(source)
    model = assembly.projects["app"]
    web = model["services"]["web"]
    assert web["privileged"] is False and web["command"] == ["sleep", "60"]
    assert web["volumes"][0]["source"] == str(tmp_path / "app" / "literal")
    assert web["volumes"][1]["source"] == str(tmp_path / "output")
    assert model["configs"]["local"]["file"] == str(tmp_path / "app" / "config.txt")
    assert model["secrets"]["manual"]["file"] == str(tmp_path / "secret.txt")


def test_native_short_mount_options_keep_variable_and_fragment_origins(tmp_path):
    source = recipe(tmp_path, {"app": [{
        "services": {"web": {
            "image": "busybox:1.36",
            "volumes": [
                "./literal:/literal:ro,z",
                "{{ var:mount }}",
                "state:/state:ro,nocopy",
            ],
        }},
        "volumes": {"state": {}},
    }]}, variables={"mount": "./manual:/manual:ro,z"})
    mounts = assemble_experiment(source).projects["app"]["services"]["web"]["volumes"]
    assert mounts[0]["source"] == str(tmp_path / "app/literal")
    assert mounts[1]["source"] == str(tmp_path / "manual")
    assert all(mount["read_only"] for mount in mounts)
    assert mounts[0]["bind"]["selinux"] == mounts[1]["bind"]["selinux"] == "z"
    assert mounts[2]["source"] == "state" and mounts[2]["volume"]["nocopy"]


@pytest.mark.parametrize(("reference", "message"), [
    ("{{ ref:missing#/services/web/image }}", "project does not exist"),
    ("{{ ref:app#/services/missing/image }}", "field does not exist"),
    ("{{ ref:app#/services/web/command/01 }}", "field does not exist"),
    ("{{ ref:app#/services/web/labels/bad~2key }}", "Pointer escape"),
    ("{{ ref:app }}", "expected project"),
    ("{{ ref:app#/services/web/image }}", "circular reference"),
])
def test_invalid_references_report_the_problem(tmp_path, reference, message):
    source = recipe(tmp_path, {"app": [{"services": {"web": {"image": reference, "command": ["sleep", "60"]}}}]})
    with pytest.raises(RecipeError, match=message):
        assemble_experiment(source)


def test_cross_project_cycle_and_reference_to_parent_cycle(tmp_path):
    source = recipe(tmp_path, {
        "a": [{"services": {"web": {"image": "{{ ref:b#/services/web/image }}"}}}],
        "b": [{"services": {"web": {"image": "{{ ref:a#/services/web/image }}"}}}],
    })
    with pytest.raises(RecipeError, match="circular reference"):
        assemble_experiment(source)
    source = recipe(tmp_path, {"app": [{"services": {"web": {"image": "busybox:1.36", "environment": {"WHOLE": "{{ ref:app#/services/web }}"}}}}]})
    with pytest.raises(RecipeError, match="circular reference"):
        assemble_experiment(source)


@pytest.mark.parametrize(("fragment", "variables", "message"), [
    ({"name": "forbidden", "services": {}}, None, "must omit name"),
    ({"include": ["nested.yaml"]}, None, "nested includes"),
    ({"services": {"web": {"image": "busybox", "profiles": ["dev"]}}}, None, "profiles"),
    ({"services": {"web": {"image": "{{ var:missing }}"}}}, None, "undefined experiment variable"),
    ({"services": {"web": {"image": "busybox"}}}, {"unused": "x"}, "unused variables"),
    ({"services": {"web": {"image": "prefix-{{ var:model }}"}}}, {"model": "x"}, "embedded in a string"),
    ({"services": {"web": {"image": "{{ function:x }}"}}}, None, "unknown placeholder"),
    ({"services": {"web": {"image": "${IMAGE}"}}}, None, "environment interpolation"),
    ({"services": {"web": {"image": "busybox", "environment": ["INHERITED"]}}}, None, "KEY=value"),
    ({"services": {"web": {"image": "busybox", "environment": {"INHERITED": None}}}}, None, "implicit host"),
    ({"services": {"web": {"image": "busybox", "environment": {"INHERITED": "{{ var:value }}"}}}}, {"value": None}, "implicit host"),
    ({"services": ["web"]}, None, "expected a mapping"),
    ({"services": {"web": "busybox"}}, None, "expected a service mapping"),
    ({"services": {"web": {"image": "{{ auto }}"}}}, None, "unsupported at this Compose field"),
    ({"services": {"web": {"image": "busybox", "ports": [{"target": 80, "published": "{{ auto:2 }}"}]}}}, None, "constraints are only"),
    ({"networks": {"n": {"external": True, "name": "{{ auto }}"}}}, None, "external network"),
    ({"networks": {"n": {"ipam": {"config": [{"subnet": "{{ auto:33 }}"}]}}}}, None, "invalid subnet constraint"),
])
def test_input_constraints(tmp_path, fragment, variables, message):
    source = recipe(tmp_path, {"app": [fragment]}, variables=variables)
    with pytest.raises(RecipeError, match=message):
        assemble_experiment(source)


@pytest.mark.parametrize("content", [
    "projects: {}\nprojects: {}\n",
    "projects: {}\nmetadata: {}\n",
    "projects: {'../escape': [fragment.yaml]}\n",
    "projects: {app: []}\n",
    "projects: {app: [missing.yaml]}\n",
    "projects: &cycle {app: *cycle}\n",
    "!!python/object/apply:os.system ['false']\n",
])
def test_invalid_yaml_and_experiment_shape(tmp_path, content):
    path = tmp_path / "invalid.yaml"
    path.write_text(content)
    with pytest.raises(RecipeError):
        assemble_experiment(path)


def test_cli_json_human_and_errors(tmp_path, capsys):
    source = HERE / "agent-inference.yaml"
    assert cli.main(["--output", "json", "inspect", str(source)]) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert captured.err == "" and data["status"] == "partial" and data["command"] == "inspect"
    assert data["schema_version"] == 2 and data["warnings"][0]["code"] == "allocation_pending"
    assert cli.main(["assemble", str(source), "--destination", str(tmp_path / "out"), "--output", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert all(Path(p["file"]).exists() for p in data["data"]["projects"].values())
    assert cli.main(["inspect", str(source)]) == 0
    assert "Experiment Compose assembly" in capsys.readouterr().out
    assert cli.main(["assemble", str(source), "--output", "json"]) == 2
    assert json.loads(capsys.readouterr().out)["errors"][0]["code"] == "usage_error"
    assert cli.main(["inspect", str(tmp_path / "missing.yaml"), "--output=json"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_export_failure_has_no_partial_destination(tmp_path, monkeypatch):
    assembly = assemble_experiment(HERE / "agent-inference.yaml")
    destination = tmp_path / "out"
    original_write = Path.write_text

    def fail_second_file(path, *args, **kwargs):
        if path.name == "website.compose.yaml":
            raise OSError("simulated write failure")
        return original_write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_second_file)
    with pytest.raises(RecipeError, match="export failed"):
        export_assembly(assembly, destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".wcs-recipe-*"))


def test_snapshot_keeps_initial_bytes(tmp_path, monkeypatch):
    import wcs_recipe.assembly as module
    source = recipe(tmp_path, {'zeta': ['services:\n  app:\n    image: busybox:1.36\n'], 'alpha': ['services:\n  app:\n    image: busybox:1.36\n']})
    initial = source.read_bytes()
    merge = module._merge
    def changing_merge(*args):
        source.write_text('modified after initial read')
        return merge(*args)
    monkeypatch.setattr(module, '_merge', changing_merge)
    assembly = assemble_experiment(source)
    assert list(assembly.projects) == ['zeta', 'alpha']
    export_assembly(assembly, tmp_path / 'out')
    assert assembly.experiment_snapshot.read_bytes() == initial


def test_snapshot_write_failure_atomic(tmp_path, monkeypatch):
    assembly = assemble_experiment(HERE / 'agent-inference.yaml')
    write = Path.write_bytes
    def fail(path, *args, **kwargs):
        if path.name == 'experiment.yaml':
            raise OSError('snapshot failed')
        return write(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_bytes', fail)
    with pytest.raises(RecipeError, match='export failed'):
        export_assembly(assembly, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()
    assert not list(tmp_path.glob('.wcs-recipe-*'))


@pytest.mark.parametrize('option', ['--destination', '-dest'])
def test_destination_alias(tmp_path, option, capsys):
    destination = tmp_path / 'out'
    assert cli.main(['assemble', str(HERE / 'agent-inference.yaml'), option, str(destination), '-o', 'json']) == 0
    data = json.loads(capsys.readouterr().out)['data']
    assert Path(data['experiment_snapshot']).read_bytes() == (HERE / 'agent-inference.yaml').read_bytes()
    assert cli.main(['assemble', str(HERE / 'agent-inference.yaml'), option, str(destination), '-o', 'json']) == 1
    assert json.loads(capsys.readouterr().out)['errors'][0]['code'] == 'export_failed'
