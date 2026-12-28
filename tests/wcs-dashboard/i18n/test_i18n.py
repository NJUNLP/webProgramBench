"""Resource consistency and catalog references, with no runtime services."""
import json
from pathlib import Path
import re

from wcs_recipe.yaml_io import load_yaml

REPO = Path(__file__).resolve().parents[3]
LANGUAGES = REPO / 'packages/wcs-dashboard/web/public/i18n'


def flatten(value, prefix=''):
    return {key: text for name, item in value.items()
            for key, text in (flatten(item, prefix+name+'.').items() if isinstance(item, dict)
                              else [(prefix+name, item)])}


def test_resources_and_builtin_catalogs():
    zh = flatten(json.loads((LANGUAGES/'zh_CN.json').read_text()))
    en = flatten(json.loads((LANGUAGES/'en_US.json').read_text()))
    assert zh.keys() == en.keys()
    for key in zh:
        assert isinstance(zh[key], str) and zh[key] and isinstance(en[key], str) and en[key]
        assert set(re.findall(r'{{\s*(\w+)\s*}}', zh[key])) == set(re.findall(r'{{\s*(\w+)\s*}}', en[key])), key
    def check(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.endswith('_key') and key != 'task_key':
                    assert item in zh, item
                elif key == 'component_keys':
                    assert set(item) <= zh.keys()
                else:
                    check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)
    from wcs_dashboard.catalog import tasks, recipes
    check(recipes(REPO))
    check(tasks(REPO))


def test_task_literal_label_can_override_a_shared_localized_label(tmp_path):
    from wcs_dashboard import catalog
    folder = tmp_path/'workflows'
    folder.mkdir()
    (folder/'flows.py').write_text((Path(__file__).parent/'inputs/flows.py').read_text().replace(
        "parameter(label_key='fields.workers')", "parameter(label='Custom workers')"))
    field = next(f for f in next(t for t in catalog.tasks(tmp_path) if t['key']=='flows.py:endpoint')['fields'] if f['key'] == 'workers')
    assert field['label'] == 'Custom workers' and 'label_key' not in field
