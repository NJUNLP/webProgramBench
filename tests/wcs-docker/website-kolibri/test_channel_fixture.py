"""The offline Kolibri Studio drives under src/test_channels stay complete and mounted."""

import hashlib
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SITE = ROOT / "docker/websites/kolibri/src"

# Facts declared by the Studio channel database on each drive: name, version, license
# of every non-topic node. This is the publishers' declaration, not an independent review.
CHANNELS = {
    "5d53b37cc90e50128a40e293d9fadb27": ("Global Youth Communities", 2, "Public Domain"),
    "b06dd546e8ba4b44bf921862c9948ffe": ("WiiXii", 45, "CC BY-SA"),
    "305b12ea5ea84fa18f933705c23f5ee0": ("School of Thought", 2, "CC BY"),
}


def scene_channels():
    """Drive numbers and channel IDs that the acceptance scene expects at runtime."""
    sys.path.insert(0, str(ROOT / "tests"))
    spec = importlib.util.spec_from_file_location(
        "kolibri_scene_support", ROOT / "tests/wcs-docker/website-kolibri/support.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.OFFLINE_CHANNELS


def target_binds():
    """Container path, host directory and read-only flag of each website target bind mount."""
    fragment = yaml.safe_load((ROOT / "docker/websites/kolibri/compose.yaml").read_text())
    website = ROOT / "docker/websites/kolibri"
    return {
        volume["target"]: ((website / volume["source"]).resolve(), volume.get("read_only"))
        for volume in fragment["services"]["target"]["volumes"]
        if isinstance(volume, dict) and volume.get("type") == "bind"
    }


def test_compose_mounts_exactly_the_drives_the_scene_expects():
    channels = scene_channels()
    assert len(channels) == len(CHANNELS) == 3
    assert sorted(channels.values()) == sorted(CHANNELS)
    assert target_binds() == {
        f"/media/wcs-drive-{number}": ((SITE / f"test_channels/drive-{number}").resolve(), True)
        for number in channels
    }


@pytest.mark.parametrize("number", [1, 2, 3])
def test_drive_is_a_complete_offline_export(number):
    channel = scene_channels()[number]
    name, version, license_name = CHANNELS[channel]
    content = SITE / f"test_channels/drive-{number}/KOLIBRI_DATA/content"

    # Kolibri's local import finds a drive by this exact layout.
    databases = content / "databases"
    assert [path.name for path in databases.iterdir()] == [f"{channel}.sqlite3"]
    connection = sqlite3.connect(f"file:{databases / (channel + '.sqlite3')}?mode=ro", uri=True)
    assert connection.execute("PRAGMA quick_check").fetchall() == [("ok",)]
    assert connection.execute(
        "SELECT id, name, version FROM content_channelmetadata"
    ).fetchall() == [(channel, name, version)]
    assert {row[0] for row in connection.execute(
        "SELECT DISTINCT license_name FROM content_contentnode WHERE kind != 'topic'"
    )} == {license_name}

    manifest = json.loads((content / "manifest.json").read_bytes())
    serialized = json.dumps(manifest["channels"], sort_keys=True).encode("utf-8")
    assert hashlib.md5(serialized).hexdigest() == manifest["channel_list_hash"]
    (entry,) = manifest["channels"]
    assert (entry["id"], entry["version"]) == (channel, version)
    selected = set(entry["include_node_ids"])
    parents = dict(connection.execute("SELECT id, parent_id FROM content_contentnode"))
    kinds = dict(connection.execute("SELECT id, kind FROM content_contentnode"))
    # A selected topic brings all of its descendants.
    included = {node for node in parents if selected.intersection(ancestors(node, parents))}
    assert included, "the manifest selects no content"

    files = {path.name: path for path in (content / "storage").rglob("*") if path.is_file()}
    used, with_content = set(), set()
    for node, local_file, extension, size, thumbnail in connection.execute(
        "SELECT contentnode_id, local_file_id, extension, file_size, thumbnail FROM content_file"
        " WHERE contentnode_id IN (%s)" % ",".join("?" * len(included)),
        sorted(included),
    ):
        # Kolibri names a content file by the MD5 digest recorded in the database.
        name = f"{local_file}.{extension}"
        path = files[name]
        assert path.stat().st_size == size, path
        assert hashlib.md5(path.read_bytes()).hexdigest() == local_file, path
        used.add(name)
        if not thumbnail:
            with_content.add(node)
    assert with_content == {node for node in included if kinds[node] != "topic"}
    # Thumbnails of other nodes may ride along; nothing undeclared may be on the drive.
    declared = {
        f"{local_file}.{extension}"
        for local_file, extension in connection.execute(
            "SELECT DISTINCT local_file_id, extension FROM content_file"
        )
    }
    assert set(files) - used <= declared


def ancestors(node, parents):
    while node is not None:
        yield node
        node = parents.get(node)
