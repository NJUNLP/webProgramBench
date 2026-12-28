import json
from pathlib import Path

import pytest

from wcs_resource_manager import cli
from wcs_resource_manager.compose import ComposeParseError, parse_compose


def _write(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "compose.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def _resource(data: dict, kind: str, key: str) -> dict:
    return next(item for item in data["resources"] if item["kind"] == kind and item["key"] == key)


def _borrows(data: dict, resource: dict) -> list[dict]:
    return [item for item in data["borrowings"] if item["resource_id"] == resource["id"]]


def test_extracts_concrete_resources_and_service_borrowings(tmp_path):
    compose = _write(tmp_path, """
name: ground42
services:
  web:
    container_name: ground42.web
    build: .
    image: example/web:dev
    networks:
      isolated:
        ipv4_address: 172.28.42.2
      mail: {}
    ports:
      - "127.0.0.1:16042:6080"
    volumes:
      - ./work:/app/work
      - ../source:/app/source:ro
      - data:/app/data
      - /scratch
    configs:
      - source: ca
        target: /etc/ca.pem
    secrets:
      - api
  worker:
    network_mode: service:web
    volumes:
      - data:/app/data
  mail:
    image: example/mail:stable
    networks:
      isolated:
        ipv4_address: 172.28.42.20
    volumes:
      - maildata:/mail
networks:
  isolated:
    ipam:
      config:
        - subnet: 172.28.42.0/24
          gateway: 172.28.42.1
  mail:
    external: true
    name: experiment42-mail
volumes:
  data: {}
  maildata: {}
configs:
  ca:
    file: ./ca.pem
secrets:
  api:
    file: ./api-key
""")
    plan, warnings = parse_compose(compose)
    data = plan.as_dict()

    assert warnings == []
    assert data["project"] == "ground42"
    assert "borrower_id" not in data
    assert _resource(data, "project", "ground42")
    assert _resource(data, "network", "ground42_isolated")
    assert _resource(data, "subnet", "172.28.42.0/24")
    assert _resource(data, "ip_address", "ground42_isolated/172.28.42.2")
    assert _resource(data, "container", "ground42.web")
    assert _resource(data, "container", "ground42-worker-1")
    assert _resource(data, "volume", "ground42_data")
    assert _resource(data, "volume", "ground42_maildata")
    assert _resource(data, "host_port", "tcp/127.0.0.1/16042")
    assert _resource(data, "image_tag", "example/web:dev")
    assert _resource(data, "bind_path", str((tmp_path / "work").resolve()))
    assert _resource(data, "bind_path", str((tmp_path / "../source").resolve()))
    assert _resource(data, "bind_path", str((tmp_path / "api-key").resolve()))
    assert _resource(data, "config", "ground42_ca")
    assert _resource(data, "secret", "ground42_api")

    data_uses = _borrows(data, _resource(data, "volume", "ground42_data"))
    assert {(item["service"], item["usage"], item["access"]) for item in data_uses} == {
        (None, "create", None), ("web", "mount", "write"), ("worker", "mount", "write")
    }
    shared_container = _borrows(data, _resource(data, "container", "ground42.web"))
    assert any(item["service"] == "worker" and item["usage"] == "share_network_namespace" for item in shared_container)
    external = _resource(data, "network", "experiment42-mail")
    assert external["attributes"]["external"] is True
    assert any(item["usage"] == "reference" for item in _borrows(data, external))
    source_uses = _borrows(data, _resource(data, "bind_path", str((tmp_path / "../source").resolve())))
    assert source_uses[0]["access"] == "read"
    assert all(item["project"] == "ground42" and "borrower_id" not in item for item in data["borrowings"])


def test_long_syntax_ranges_tmpfs_and_dynamic_allocations(tmp_path):
    compose = _write(tmp_path, """
name: sample
services:
  api:
    networks: [default]
    ports:
      - target: 80
        published: "18080-18081"
        protocol: tcp
      - "8080-8081:90-91/udp"
      - "443"
    volumes:
      - type: bind
        source: ./state
        target: /state
        read_only: true
      - type: volume
        target: /anonymous
      - type: tmpfs
        target: /cache
        tmpfs:
          size: 16777216
    tmpfs:
      - /run:rw,size=16m
networks:
  default: {}
""")
    plan, warnings = parse_compose(compose)
    data = plan.as_dict()

    assert {item["key"] for item in data["resources"] if item["kind"] == "host_port"} == {
        "range/sample/api/0/tcp", "udp/*/8080", "udp/*/8081", "auto/sample/api/3/0/tcp"
    }
    assert len([item for item in data["resources"] if item["kind"] == "tmpfs"]) == 2
    assert _resource(data, "volume", "sample-api-1:/anonymous")["attributes"]["anonymous"] is True
    assert _resource(data, "subnet", "auto/sample_default")["attributes"]["dynamic"] is True
    state = _borrows(data, _resource(data, "bind_path", str((tmp_path / "state").resolve())))
    assert state[0]["access"] == "read"
    assert {warning["code"] for warning in warnings} == {"dynamic_subnet", "dynamic_host_port", "host_port_range"}


def test_cli_outputs_one_json_object_and_readable_human(tmp_path, capsys):
    compose = _write(tmp_path, "name: sample\nservices:\n  web:\n    image: nginx:stable\n")
    assert cli.main(["compose", "parse", str(compose), "--output", "json"]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert captured.err == ""
    assert captured.out.count("\n") == 1
    assert result["command"] == "compose.parse"
    assert result["status"] == "partial"  # implicit Docker subnet
    assert result["data"]["project"] == "sample"

    assert cli.main(["--output", "human", "compose", "parse", str(compose)]) == 0
    human = capsys.readouterr().out
    assert "Compose resource requests" in human
    assert "sample_default" in human
    assert "sample-web-1" in human


@pytest.mark.parametrize("content, message", [
    ("name: x\nname: y\nservices: {}\n", "already defined"),
    ("name: sample\nservices: {web: {}}\nnetworks: {default: {ipam: {config: [{subnet: 172.28.1.1/24}]}}}\n", "network CIDR"),
    ("name: sample\nservices: {web: {volumes: [missing:/data]}}\n", "undeclared volume"),
    ("name: sample\nservices: {web: {ports: ['${PORT}:80']}}\n", "unrendered Compose variable"),
])
def test_parser_rejects_incomplete_or_ambiguous_resources(tmp_path, content, message):
    with pytest.raises(ComposeParseError, match=message):
        parse_compose(_write(tmp_path, content))


def test_project_name_defaults_to_compose_directory(tmp_path):
    compose = _write(tmp_path, "services:\n  on:\n    image: nginx\n")
    inferred, _ = parse_compose(compose)
    assert inferred.project == tmp_path.name
    assert any(resource.key == f"{tmp_path.name}-on-1" for resource in inferred.resources)


def test_project_name_with_dot_uses_compose_effective_name(tmp_path, capsys):
    project = "test--main_exp__website-fixture__pi-agent__gpt-5.6-sol__run-1__20260921"
    effective_project = project.replace(".", "")
    compose = _write(tmp_path, f"name: {project}\nservices:\n  web:\n    image: nginx\n")

    assert cli.main(["compose", "parse", str(compose), "--output", "json"]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["data"]["project"] == effective_project
    assert "borrower_id" not in result["data"]
    assert _resource(result["data"], "project", effective_project)
    assert _resource(result["data"], "container", f"{effective_project}-web-1")


def test_compose_project_name_is_not_overridden_by_host_environment(tmp_path, monkeypatch):
    compose = _write(tmp_path, "name: from-file\nservices:\n  web:\n    image: nginx\n")
    (tmp_path / ".env").write_text("COMPOSE_PROJECT_NAME=from-dot-env\n", encoding="utf-8")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "from-shell")

    plan, _ = parse_compose(compose)
    assert plan.project == "from-file"


def test_build_only_service_has_image_request_without_runtime_container(tmp_path):
    compose = _write(tmp_path, "name: images\nservices:\n  base:\n    scale: 0\n    build: .\n    image: local/base:dev\n")
    plan, warnings = parse_compose(compose)
    data = plan.as_dict()
    assert {warning["code"] for warning in warnings} == {"dynamic_subnet"}
    assert _resource(data, "image_tag", "local/base:dev")
    assert _resource(data, "network", "images_default")
    assert not any(resource["kind"] == "container" for resource in data["resources"])


def test_cli_parse_errors_keep_json_envelope(tmp_path, capsys):
    compose = _write(tmp_path, "not: compose\n")
    assert cli.main(["compose", "parse", str(compose), "--output", "json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "error"
    assert result["command"] == "compose.parse"
    assert result["data"] is None
    assert result["errors"][0]["code"] == "compose_parse_failed"
