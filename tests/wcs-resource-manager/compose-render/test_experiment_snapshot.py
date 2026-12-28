"""Definition bytes share render's input capture and publication boundary."""

from contextlib import closing

import pytest
from wcs_resource_manager import compose_render as module
from wcs_resource_manager.ledger import ResourceError, Ledger, local_identity


def test_definition_uses_captured_bytes_and_retry_checks_it(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    source = batch_factory()
    snapshot = source / "experiment.yaml"
    original = snapshot.read_bytes()
    snapshot.write_bytes(original + b'providers: {example: {api_key_env: EXAMPLE_KEY}}\n')
    original = snapshot.read_bytes()
    read_batch = module.read_batch

    def read_then_modify(*args):
        captured = read_batch(*args)
        snapshot.write_bytes(original + b"# changed after capture\n")
        return captured

    monkeypatch.setattr(module, "read_batch", read_then_modify)
    destination = tmp_path / "run"
    result = module.render_compose(source, destination, settings)
    assert (destination / "experiment.yaml").read_bytes() == original
    assert result["experiment_snapshot"] == str(destination / "experiment.yaml")
    monkeypatch.setattr(module, "read_batch", read_batch)
    snapshot.write_bytes(original)
    retry = module.render_compose(source, destination, settings)
    assert retry["reused"]
    (destination / "experiment.yaml").write_bytes(original + b"# direct edit\n")
    with pytest.raises(ResourceError) as error:
        module.render_compose(source, destination, settings)
    assert error.value.code == "render_output_mismatch"
    with closing(Ledger(settings.path("WCS_RESOURCE_STATE_DIR"), local_identity(fake_engine[0]))) as ledger:
        assert ledger.batch(destination)["phase"] == "reserved"
        assert ledger.graph(destination)[0]


def test_snapshot_write_failure_rolls_back(tmp_path, settings, fake_engine, batch_factory, monkeypatch):
    write = module._write

    def fail_snapshot(path, content):
        if path.name == "experiment.yaml":
            raise OSError("snapshot write failed")
        write(path, content)

    monkeypatch.setattr(module, "_write", fail_snapshot)
    destination = tmp_path / "run"
    with pytest.raises(ResourceError, match="snapshot write failed"):
        module.render_compose(batch_factory(), destination, settings)
    assert not destination.exists()
    assert not list(tmp_path.glob(".wcs-render-*"))
    with closing(Ledger(settings.path("WCS_RESOURCE_STATE_DIR"), local_identity(fake_engine[0]))) as ledger:
        assert ledger.batch(destination) is None
        assert ledger.graph() == ([], [])
