from dataclasses import replace
from exp_unit_support import populate
from wcs_exp.operations import stop


def test_damaged_configuration_stops_only_registered_ids(registered):
    directory, settings, client, *_ = registered
    populate(registered)
    (directory / "zeta.compose.yaml").unlink()
    data = stop(directory, settings)
    assert data["reservation_state"] == "reserved"
    client.containers.get.assert_called_once_with("owned-container")
    client.containers.get.return_value.stop.assert_called_once()
    client.containers.get.return_value.remove.assert_not_called()
