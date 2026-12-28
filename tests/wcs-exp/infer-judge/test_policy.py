"""Restored sandboxes load the site blacklist from their Compose mounts."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys
from wcs_recipe.yaml_io import dump_yaml, load_yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from workflows.judge import environment


def test_ckan_restore_uses_website_policy_without_a_site_specific_compose_fragment(tmp_path, monkeypatch):
    judge, infer = tmp_path / 'judge', tmp_path / 'infer'
    for directory in (judge, infer):
        directory.mkdir()
        (directory / 'experiment.yaml').write_text(dump_yaml({'metadata': {'website': 'ckan'}, 'database_password': 'app'}))
    result = infer / 'artifacts/inference/result.json'
    result.parent.mkdir(parents=True)
    result.write_text('{"model":"fixture"}')
    monkeypatch.setattr(environment, 'source_record', lambda *_: {'image_id': 'sha256:demo', 'record': 'commit'})
    monkeypatch.setattr(environment, 'runtime', SimpleNamespace(get=lambda: SimpleNamespace(root_flow_run_id='run')))
    monkeypatch.setattr(environment, 'current_settings', lambda: None)
    assemblies = []
    monkeypatch.setattr(environment, 'export_assembly', lambda assembly, _: assemblies.append(assembly))
    monkeypatch.setattr(environment, 'render_compose', lambda *_: None)
    observed = environment.restore_task.fn(judge, infer, judge / 'run')
    fragments = load_yaml(Path(observed['definition']))['projects']['sandbox']
    assert all(Path(fragment).is_file() for fragment in fragments)
    mounted = load_yaml(Path(fragments[-1]))['services']['proxy']['volumes'][0]
    assert Path(mounted['source']).relative_to(environment.REPO).as_posix() == 'docker/websites/ckan/scripts/url-blacklist.txt'
    assert mounted['read_only'] and mounted['target'] == '/opt/wcs/site.txt'
    volumes = {volume['target']: volume
               for volume in assemblies[0].projects['sandbox']['services']['proxy']['volumes']}
    assert volumes[mounted['target']] == mounted
    global_policy = volumes['/opt/wcs/global.txt']
    assert Path(global_policy['source']).relative_to(environment.REPO).as_posix() == 'docker/shared/sandbox/proxy/global.txt'
    assert global_policy['read_only']
    descriptor = json.loads(Path(volumes['/opt/wcs/descriptor.json']['source']).read_text())
    assert {global_policy['target'], mounted['target']} <= set(descriptor['policyFiles'])
