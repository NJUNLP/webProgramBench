from wcs_dashboard.workflow_views import snapshot


def test_prefect_progress_uses_task_attempt_and_latest_snapshot(monkeypatch):
    monkeypatch.setattr('wcs_dashboard.workflow_views.catalog.tasks',lambda cwd:[{'entrypoint':'flow.py:run','children':[{'name':'multi','kind':'task','title':'Analyze'}]}])
    data={'run_id':'root','entrypoint':'flow.py:run','flows':[{'run_id':'child','name':'user-flow','parent_task_run_id':'wrapper'}],
          'tasks':[{'task_run_id':'wrapper','flow_run_id':'root','name':'wrapper','run_count':1,'inputs':{}},
                   {'task_run_id':'one','flow_run_id':'child','name':'multi-random','run_count':2,'inputs':{}},
                   {'task_run_id':'two','flow_run_id':'child','name':'join','run_count':1,'inputs':{'wait_for':[{'input_type':'task_run','id':'one'}]}}],
          'artifacts':[{'type':'progress','task_run_id':'one','data':100,'description':'scan','updated':'1',
                        'metadata':{'attempt':'1','wcs_progress':'{"phase":"scan","completed":100,"total":100}'}},
                       {'type':'progress','task_run_id':'one','data':40,'description':'scan','updated':'2',
                        'metadata':{'attempt':'2','wcs_progress':'{"phase":"scan","completed":40,"total":100}'}},
                       {'type':'progress','task_run_id':'one','data':55,'description':'scan','updated':'3',
                        'metadata':{'attempt':'2','wcs_progress':'{"phase":"scan","completed":55,"total":100}'}},
                       {'type':'progress','task_run_id':'two','data':0,'description':'join','updated':'4','metadata':{}}]}
    result=snapshot('.',data)['graph']
    assert len(result['nodes'])==2
    first,second=result['nodes']
    assert first['title']=='Analyze' and first['progress'][0]['completed']==55
    assert len(first['progress'])==1
    assert second['progress'][0]['percent']==0
    assert result['edges']==[{'source':'one','target':'two'}]


def test_nested_flows_use_native_parentage_and_task_keys(monkeypatch):
    monkeypatch.setattr('wcs_dashboard.workflow_views.catalog.tasks', lambda cwd: [{
        'entrypoint':'flow.py:run','name':'pipeline','kind':'flow','title':'Pipeline',
        'children':[{'name':'analysis','kind':'flow','title':'Analyze','children':[
            {'kind':'task','name':'scan','task_key':'stable-task','title':'Scan source'}]}]}])
    data = {'run_id':'submission','entrypoint':'flow.py:run','artifacts':[],
        'flows':[{'run_id':'user','name':'generated-name','flow_name':'pipeline','parent_task_run_id':'wrapper'},
                 {'run_id':'subflow','name':'other-generated-name','flow_name':'analysis','state':'Completed',
                  'state_type':'COMPLETED','parent_task_run_id':'sub-wrapper'}],
        'tasks':[{'task_run_id':'wrapper','name':'wrapper','flow_run_id':'submission','run_count':1,'inputs':{}},
                 {'task_run_id':'sub-wrapper','name':'analysis','flow_run_id':'user','run_count':1,'inputs':{}},
                 {'task_run_id':'scan-task','name':'arbitrary-runtime-name','task_key':'stable-task',
                  'flow_run_id':'subflow','run_count':1,'inputs':{}}]}
    graph = snapshot('.', data)['graph']
    assert graph['root'] == 'user'
    assert [(s['id'], s['parent_id'], s['title']) for s in graph['scopes']] == [
        ('user',None,'Pipeline'), ('subflow','user','Analyze')]
    subflow, scan = graph['nodes']
    assert subflow['kind'] == 'flow' and subflow['child_flow_run_id'] == 'subflow'
    assert subflow['scope_id'] == 'user' and subflow['state_type'] == 'COMPLETED'
    assert scan['title'] == 'Scan source' and scan['scope_id'] == 'subflow'


def test_current_progress_does_not_read_host_execution_evidence(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4
    from wcs_exp import workflow

    identity=uuid4()
    root=SimpleNamespace(id=identity,name='native-flow',state_name='Running',
        state_type=SimpleNamespace(value='RUNNING'),state=None,parameters={},
        deployment_id=None,parent_task_run_id=None)
    connection=SimpleNamespace(read_flow_run=lambda _:root,read_artifacts=lambda **_:[])
    monkeypatch.setattr(workflow,'client',lambda settings:nullcontext(connection))
    monkeypatch.setattr(workflow,'_tree',lambda connection,root:({identity:root},[]))
    evidence=Mock(return_value=[{'execution_id':'host-evidence'}])
    monkeypatch.setattr(workflow,'_evidence',evidence)
    current=workflow.status(str(identity),None,include_evidence=False)
    assert current['state_type']=='RUNNING' and 'remote_executions' not in current
    evidence.assert_not_called()
    assert workflow.status(str(identity),None)['remote_executions']==[{'execution_id':'host-evidence'}]
    evidence.assert_called_once()


def test_flow_loop_uses_latest_native_progress_and_iteration(monkeypatch):
    monkeypatch.setattr('wcs_dashboard.workflow_views.catalog.tasks', lambda cwd: [{
        'entrypoint': 'flow.py:run', 'name': 'pipeline', 'kind': 'flow',
        'children': [{'name': 'refine-loop', 'kind': 'flow', 'title': 'Refine'}]}])
    data = {'run_id': 'submission', 'entrypoint': 'flow.py:run',
        'flows': [{'run_id': 'pipeline', 'name': 'pipeline', 'parent_task_run_id': 'wrapper'},
                  {'run_id': 'loop', 'name': 'refine-loop', 'parent_task_run_id': 'loop-wrapper',
                   'parameters': {'iteration': 3}, 'state': 'Running', 'state_type': 'RUNNING'}],
        'tasks': [{'task_run_id': 'wrapper', 'name': 'wrapper', 'flow_run_id': 'submission',
                   'run_count': 1, 'inputs': {}},
                  {'task_run_id': 'loop-wrapper', 'name': 'refine-loop', 'flow_run_id': 'pipeline',
                   'run_count': 1, 'inputs': {}}],
        'artifacts': [
            {'type': 'progress', 'task_run_id': None, 'flow_run_id': 'loop', 'data': 25,
             'updated': '1', 'metadata': {'wcs_progress': '{"phase":"refine","iteration":1,"score":0.4}'}},
            {'type': 'progress', 'task_run_id': None, 'flow_run_id': 'loop', 'data': 75,
             'updated': '2', 'metadata': {'wcs_progress': '{"phase":"refine","iteration":3,"score":0.65}'}}]}
    graph = snapshot('.', data)['graph']
    scope = next(item for item in graph['scopes'] if item['id'] == 'loop')
    node = graph['nodes'][0]
    assert scope['iteration'] == node['iteration'] == 3
    assert scope['progress'] == node['progress']
    assert len(node['progress']) == 1
    assert node['progress'][0]['iteration'] == 3
    assert node['progress'][0]['score'] == 0.65
    assert node['progress'][0]['percent'] == 75


def test_independent_retry_replaces_only_the_matching_parallel_slot(monkeypatch):
    definition = {
        'key': 'pipeline', 'entrypoint': 'pipeline.py:run', 'name': 'pipeline', 'kind': 'flow',
        'children': [{'key': 'group', 'entrypoint': 'group.py:run', 'name': 'group',
                      'kind': 'flow', 'parallel_branch': True, 'retryable': True, 'refinable': True}],
    }
    monkeypatch.setattr('wcs_dashboard.workflow_views.catalog.tasks', lambda cwd: [definition])

    def native(run, flow, parent, state, created='1', **extra):
        return {'run_id': run, 'name': flow, 'flow_name': flow, 'created': created,
                'parent_task_run_id': parent, 'state': state.title(), 'state_type': state, **extra}

    def tracker(identity, owner):
        return {'task_run_id': identity, 'name': identity, 'flow_run_id': owner, 'run_count': 1}

    data = {'run_id': 'root', 'entrypoint': 'pipeline.py:run', 'flows': [
        native('pipeline-id', 'pipeline', 'root-slot', 'RUNNING'),
        native('old', 'group', 'first-slot', 'CANCELLED'),
        native('other', 'group', 'second-slot', 'COMPLETED'),
        native('retry', 'wcs-workflow', 'first-slot', 'RUNNING', '2',
               parameters={'entrypoint': 'group.py:run'}),
        native('new', 'group', 'retry-wrapper', 'RUNNING', '3'),
    ], 'tasks': [
        tracker('root-slot', 'root'), tracker('first-slot', 'pipeline-id'),
        tracker('second-slot', 'pipeline-id'), tracker('retry-wrapper', 'retry'),
        tracker('work', 'new'),
    ]}
    result = snapshot('.', data)
    graph = result['graph']
    nodes = {node['task_run_id']: node for node in graph['nodes']}
    assert nodes['first-slot']['child_flow_run_id'] == 'new'
    assert nodes['first-slot']['retry_branch_id'] is None
    assert nodes['first-slot']['refine_branch_id'] is None
    assert [run['run_id'] for run in nodes['first-slot']['branch_attempts']] == ['old', 'retry']
    assert nodes['second-slot']['child_flow_run_id'] == 'other'
    assert 'retry-wrapper' not in nodes and nodes['work']['scope_id'] == 'new'
    assert sorted(group['state_type'] for group in result['parallel_groups']) == ['COMPLETED', 'RUNNING']
    assert not any(scope.get('retry_branch_id') for scope in graph['scopes'])

    data['flows'] = data['flows'][:3]
    data['tasks'] = data['tasks'][:3]
    graph = snapshot('.', data)['graph']
    nodes = {node['task_run_id']: node for node in graph['nodes']}
    scopes = {scope['id']: scope for scope in graph['scopes']}
    assert nodes['first-slot']['retry_branch_id'] == scopes['old']['retry_branch_id'] == 'old'
    assert nodes['second-slot']['retry_branch_id'] is None
    assert scopes['other']['retry_branch_id'] is None
    assert nodes['second-slot']['refine_branch_id'] == scopes['other']['refine_branch_id'] == 'other'
    assert nodes['first-slot']['refine_branch_id'] is None
