from pathlib import Path
import json

from fastapi.testclient import TestClient
from wcs_dashboard.app import create_app
from wcs_dashboard.commands import prepare
from types import SimpleNamespace


def write_recipe(root):
    (root/'source.yaml').write_text('projects:\n  main: [fragment.yaml]\nproviders: {example: {api_key_env: TEST_KEY}}\n')
    (root/'fragment.yaml').write_text('services:\n  worker:\n    image: busybox:1.36\n')


def test_library_settings_and_paths_do_not_use_ambient_cwd(tmp_path):
    write_recipe(tmp_path)
    actual=Path.cwd()
    command=prepare('wcs-recipe',['inspect','source.yaml'],tmp_path)
    events=[]
    result=command.run(events.append)
    assert result['exit_code']==0 and result['result']['status']=='partial'
    assert result['result']['data']['experiment']==str(tmp_path/'source.yaml')
    assert events[-1]['data']['result']==result['result']
    assert Path.cwd()==actual


def test_observing_twice_does_not_repeat_export(tmp_path):
    write_recipe(tmp_path)
    with TestClient(create_app(tmp_path)) as client:
        operation=client.post('/api/actions',json={'package':'wcs-recipe',
            'argv':['assemble','source.yaml','-dest','assembled']}).json()
        first=client.get(operation['events_url']).text
        second=client.get(operation['events_url']).text
        reply=client.get(operation['result_url']).json()['reply']
        assert reply['exit_code']==0
        assert (tmp_path/'assembled/experiment.yaml').read_bytes()==(tmp_path/'source.yaml').read_bytes()
        assert first==second
        rows=[json.loads(line[5:]) for line in first.splitlines() if line.startswith('data:')]
        assert len([r for r in rows if r['type']=='wcs.command.finished'])==1
        assert rows[-1]['data']['result']==reply['result']


def test_empty_inventory_never_creates_a_ledger(tmp_path):
    (tmp_path/'.env').write_text('WCS_RESOURCE_STATE_DIR=empty-state\n')
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/experiments').json()['result']['data']['batches']==[]
    assert not (tmp_path/'empty-state').exists()


def test_sse_drains_terminal_when_completion_races_an_eof_snapshot(tmp_path):
    source='urn:wcs:test:operation'
    result={'exit_code':0,'result':{'status':'ok'}}
    frames=[({'type':'wcs.command.progress','source':source,'id':'first','data':{}},1),
            ({'type':'wcs.command.finished','source':source,'id':'last','data':result},2)]
    def events(offset):
        return [frames[offset]],offset+1,True
    value=SimpleNamespace(events=events,reply=result,command=SimpleNamespace(source=source),
                          thread=SimpleNamespace(is_alive=lambda:False,join=lambda:None))
    app=create_app(tmp_path)
    app.state.operations.active['test']=value
    with TestClient(app) as client:
        rows=[json.loads(line[5:]) for line in client.get('/api/operations/test/events').text.splitlines() if line.startswith('data:')]
    assert [row['id'] for row in rows]==['first','last']


def test_restart_does_not_replay_a_command_with_missing_terminal_evidence(tmp_path):
    write_recipe(tmp_path)
    with TestClient(create_app(tmp_path)) as client:
        operation=client.post('/api/actions',json={'package':'wcs-recipe',
            'argv':['assemble','source.yaml','-dest','assembled']}).json()
        client.get(operation['events_url'])
    evidence=tmp_path/'workspace/.dashboard/operations'/operation['id']
    (evidence/'result.json').unlink()
    events=(evidence/'events.jsonl').read_text().splitlines()
    (evidence/'events.jsonl').write_text('\n'.join(events[:-1])+'\n')
    before=(tmp_path/'assembled/experiment.yaml').stat().st_mtime_ns
    with TestClient(create_app(tmp_path)) as client:
        for _ in range(2):
            assert client.get(operation['result_url']).json()['state']=='unknown'
    assert (tmp_path/'assembled/experiment.yaml').stat().st_mtime_ns==before
