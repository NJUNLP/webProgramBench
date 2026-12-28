"""Native export workflow tasks, using the existing WCS command boundaries."""

from pathlib import Path
import json
from contextlib import nullcontext
import shutil
from unittest.mock import patch

from prefect.client.orchestration import get_client
from wcs_exp.workflow import _tree
from workflows.testsuite import export as website_export


def exercise_export(output, definition):
    print('[测试] 网站导出：先执行适配脚本再 copy out；重跑复用目录；任一步失败保持 Failed。', flush=True)
    directory = output / 'export-experiment'
    container = directory / 'container/exports'
    host = directory / 'exports'
    container.mkdir(parents=True, exist_ok=True)
    host.mkdir(exist_ok=True)
    (host / 'notes.txt').write_text('unrelated file retained')
    fixtures = Path(__file__).parent / 'inputs/export'
    calls = []
    failing = None
    selected_service = 'backend/api'
    class Workspace:
        def __init__(self,*args,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def operation(self,**kwargs):return nullcontext()
        def capture(self):return {'backend':{'services':{'api':{'labels':{website_export.EXPORT_INPUTS_LABEL:'true'}}}}}

    def execute(experiment, service, argv):
        calls.append('exec')
        assert experiment == str(directory) and service == selected_service
        assert argv == ['sh', '/opt/wcs/export.sh']
        print('[命令] exec', service, *argv, flush=True)
        if failing == 'exec':
            raise RuntimeError('controlled website export failure')
        for file in fixtures.iterdir():
            shutil.copyfile(file, container / file.name)
        return {'process_exit_code': 0}

    def copy(experiment, service, source, destination):
        calls.append('copy')
        assert experiment == str(directory) and service == selected_service
        assert source == '/exports/.' and destination == 'exports'
        print('[命令] copy out', service, source, destination, flush=True)
        if failing == 'copy':
            raise RuntimeError('controlled website copy failure')
        shutil.copytree(container, host, dirs_exist_ok=True)
        return {'destination': str(host)}

    with (patch.object(website_export,'Workspace',Workspace),
          patch.object(website_export,'current_settings',return_value=None),
          patch.object(website_export.execute, 'fn', execute),
          patch.object(website_export.copy_out, 'fn', copy)):
        for _ in range(2):
            state = definition(str(directory), return_state=True)
            assert state.is_completed(), state
            result = state.result()
            assert result['endpoints_file'] == str(host / 'endpoints.json')
            assert result['schema_file'] == str(host / 'schema.json')
            for file in fixtures.iterdir():
                if file.name in ('endpoints.json', 'schema.json'):
                    expected = json.loads(file.read_text())
                    assert (host / file.name).read_text() == json.dumps(expected, ensure_ascii=False, indent=2) + '\n'
                else:
                    assert (host / file.name).read_bytes() == file.read_bytes()
        assert calls == ['exec', 'copy', 'exec', 'copy']
        assert (host / 'notes.txt').read_text() == 'unrelated file retained'
        with get_client(sync_client=True) as client:
            root = client.read_flow_run(state.state_details.flow_run_id)
            flows, tasks = _tree(client, root)
        assert len(flows) == 1 and len(tasks) == 2
        exported = next(task for task in tasks if task.name.startswith('export-website-json'))
        collected = next(task for task in tasks if task.name.startswith('collect-website-inputs'))
        assert collected.task_inputs['wait_for'][0].id == exported.id
        for failure, expected in [('exec', ['exec']), ('copy', ['exec', 'copy'])]:
            failing = failure
            calls.clear()
            state = definition(str(directory), return_state=True)
            assert state.is_failed(), state
            assert calls == expected
    assert not definition.wcs.top_level
    assert definition.wcs.children == (website_export.export_json, website_export.collect_inputs)
    return {'files': sorted(file.name for file in fixtures.iterdir()),
            'native_tasks': 2, 'repeated_export': True, 'failure_stops_downstream': True}
