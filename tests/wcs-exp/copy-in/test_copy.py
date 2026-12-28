from dataclasses import replace
import os

import pytest
from exp_unit_support import populate
from wcs_exp.operations import copy
from wcs_resource_manager.ledger import ResourceError


@pytest.mark.parametrize(
    "operand",
    ["inputs/.", "inputs/", "inputs/link", "../sibling", "dir with spaces/a:b"],
)
def test_host_operand_preserved_and_stopped_container_allowed(
    registered, monkeypatch, operand
):
    directory, settings, _, obs, _, connection = registered
    container, _ = populate(registered)
    obs["inventory"] = replace(
        obs["inventory"],
        containers=({**container, "state": "exited", "active": False},),
    )
    monkeypatch.chdir(settings.cwd)
    data = copy("in", directory, "zeta/worker", operand, "/state", settings)
    assert data["source"] == str(directory) + "/" + operand
    connection.run.assert_called_once_with(
        ["container", "cp", str(directory) + "/" + operand, "owned-container:/state"]
    )


def test_copy_in_closing_and_tar_rejected(registered):
    directory, settings, *_ = registered
    populate(registered)
    from wcs_resource_manager.workspace import Workspace

    with Workspace(directory, settings) as workspace:
        workspace.ledger.begin_closing(directory)
    with pytest.raises(ResourceError):
        copy("in", directory, "zeta/worker", "/tmp/input", "/state", settings)
    with pytest.raises(ResourceError):
        copy("in", directory, "zeta/worker", "-", "/state", settings)
