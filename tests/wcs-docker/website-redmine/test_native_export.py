"""Offline checks of site-local successful native result validation only."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from export_workflow import validate_result


def result(directory):
    host = directory / 'exports'
    return {
        'export': {'service': 'website/target', 'container_id': 'retained-target'},
        'copy': {'service': 'website/target', 'container_id': 'retained-target',
                 'destination': str(host)},
        'endpoints_file': str(host / 'endpoints.json'),
        'schema_file': str(host / 'schema.json'),
    }


def test_accepts_baseline_direct_copy_result(tmp_path):
    validate_result(tmp_path, result(tmp_path))


@pytest.mark.parametrize('section,key,value', [
    ('copy', 'destination', '.exports-private/bundle'),
    ('copy', 'service', 'website/database'),
    ('export', 'service', 'website/database'),
    ('copy', 'container_id', 'other-target'),
])
def test_rejects_wrong_copy_or_discovery(tmp_path, section, key, value):
    data = result(tmp_path)
    data[section][key] = value
    with pytest.raises(AssertionError):
        validate_result(tmp_path, data)


@pytest.mark.parametrize('key', ['endpoints_file', 'schema_file'])
def test_rejects_non_public_result_paths(tmp_path, key):
    data = result(tmp_path)
    data[key] = str(tmp_path / '.exports-private/bundle/file.json')
    with pytest.raises(AssertionError):
        validate_result(tmp_path, data)
