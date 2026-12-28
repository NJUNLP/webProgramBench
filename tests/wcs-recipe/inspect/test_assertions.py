import json
from pathlib import Path

from wcs_recipe import cli


HERE = Path(__file__).resolve().parent


def test_inspect_resolves_known_values_and_preserves_deferred_references(capsys, monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent-recipe-daemon.sock")
    assert cli.main(["inspect", str(HERE / "experiment.yaml"), "--output", "json"]) == 0
    output = capsys.readouterr()
    document = json.loads(output.out)
    assert output.err == ""
    assert document["command"] == "inspect" and document["status"] == "partial"
    data = document["data"]
    agent = data["projects"]["environment"]["compose"]["services"]["agent"]
    assert agent["environment"] == {"AGENT_MODEL": "example-model", "DNS_IMAGE": "coredns/coredns:1.11.3"}
    assert agent["dns"][0].startswith("{{ ref:")
    assert len(data["automatic_resources"]) == 3
    assert sum(not item["deferred"] for item in data["references"]) == 1
    assert all("file" not in item for item in data["projects"].values())
    assert all("name" not in item["compose"] for item in data["projects"].values())


def test_inspect_human_and_parameter_error(capsys):
    assert cli.main(["inspect", str(HERE / "experiment.yaml")]) == 0
    assert "Experiment Compose assembly" in capsys.readouterr().out
    assert cli.main(["inspect", "--output", "json"]) == 2
    assert json.loads(capsys.readouterr().out)["errors"][0]["code"] == "usage_error"
