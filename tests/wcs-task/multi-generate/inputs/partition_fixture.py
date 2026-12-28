"""Use real graph state and downstream workspace contracts with a deterministic agent."""

import asyncio
import base64
from collections import Counter
import json
import os
from pathlib import Path
import sys
from urllib.request import ProxyHandler, Request, build_opener
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
PIPELINE = ROOT / sys.argv[2]
sys.path.insert(0, str(PIPELINE))
from MultiPartition import run as partition
from MultiPartition.graph_server import GroupGraph
from MultiPartition.handoff import prepare_setup_inputs
from DynamicAnalyze import graphs, variables
from shared.lib_io import load_json, write_json
from shared.lib_gather_prepare import prepare
from shared.lib_suite_contracts import build_prompt, dynamic_artifacts, expected_setup_executions, validate_variables_redirect
from shared.lib_runtime_efg import EFGExecutionPlan
from shared.lib_opencode_server import private_server

attempts = Counter()


def fixture():
    endpoints = [
        ('projects', 'POST', '/projects', 'CREATE'),
        ('users', 'POST', '/users', 'CREATE'),
        ('update', 'PATCH', '/projects/:id', 'UPDATE'),
        ('delete', 'DELETE', '/projects/:id', 'DELETE'),
        ('unassigned', 'GET', '/unassigned', 'READ'),
    ]
    nodes = []
    for name, method, path, operation in endpoints:
        node = {'node_key': name, 'method': method, 'path': path, 'condition': 'default',
                'description': name, 'behavior_index': 0, 'operation_type': operation}
        nodes.append(node)
        behavior = {
            'description': name, 'condition': 'default',
            'input': {'request_body': {'type': 'object', 'required': [name]}},
            'output': {'status_code': 200, 'response_type': 'render'},
            'database': {'must_read': [{'table': name, 'columns': ['id']}]},
        }
        write_json(graphs.INPUT_DIR / (name + '.json'), {
            'behavior_index': 0, 'database': {'type': 'postgresql'},
            'endpoint': {'method': method, 'path': path, 'behavior': behavior},
        })
    write_json(graphs.DAG_FILE, {'nodes': nodes, 'edges': [
        {'from': 'projects', 'to': 'update'}, {'from': 'projects', 'to': 'delete'},
    ]})
    graphs.CONFIG_FILE.write_text('project: {root: /source}\ndatabase: {}\n')
    write_json(graphs.HERE.parent / 'TopoGraph-test/output/behavior-dag.json', load_json(graphs.DAG_FILE))
    write_json(graphs.HERE.parent / 'input/schema_output.json', {})
    from dynamic_topograph.store import DynamicTopoGraphStore
    store = DynamicTopoGraphStore(ROOT / 'initial-fixture')
    store.rsg_add_node('Seed', 'Website-provided resource')
    store.get_snapshot(graphs.INPUT_DIR, 'initial')
    (graphs.INPUT_DIR / 'initial_efg.json').unlink()


async def agent(task, prompt, *, model, phase, root, config):
    assert all(f'### group-{group}' in prompt for group in (1, 2))
    details = json.loads(prompt.split('```json\n', 1)[1].split('\n```', 1)[0])
    behavior = load_json(task.context_file)['endpoint']['behavior']
    assert all(details[field] == behavior[field] for field in ('input', 'output', 'database'))
    name = task.suite_name
    attempts[name] += 1
    if name == 'projects' and attempts[name] == 1:
        return 1, None  # Provider diagnostics on an attempt that deferred before selecting.
    if name == 'update' and attempts[name] == 1:
        return 1, 'Controlled OpenCode launch error'
    group = 'group-1' if name in ('projects', 'update') else 'group-2'
    selector = GroupGraph(root)
    selector.select(group)
    store = selector.store
    assert 'Seed' in store.rsg
    assert 'unfinished-update' not in store.rsg
    if name == 'unassigned':
        return 1, None  # Selected a group but left its graphs unchanged.
    if name == 'update' and attempts[name] == 2:
        store.rsg_add_node('unfinished-update', 'Uncommitted partial update')
        return 1, None
    if name == 'projects':
        environment = {**os.environ, 'OPENCODE_DB': str(root / 'fixture-opencode.db')}
        with private_server(root, root, environment) as address:
            ready = load_json(root / 'mcp.ready.json')
            assert ready['states']['dynamic-topograph'] == 'connected'
            auth = base64.b64encode(('opencode:' + environment['OPENCODE_PASSWORD']).encode()).decode()
            request = Request(address + '/api/agent', headers={'Authorization': 'Basic ' + auth})
            with build_opener(ProxyHandler({})).open(request) as response:
                agents = json.load(response)['data']
            assert any(agent['name'] == 'analyzer' for agent in agents)
    # Replay the other group's sequence, including a setup branch that is
    # not an ancestor of this target. Only the model chooses the mutations.
    parent = []
    if name in ('update', 'delete'):
        prior = next((node for node, value in store.efg.nodes(data='testsuite') if value == 'projects'), None)
        if prior is None:
            prior = store.efg_add_node('projects', [], [], [])['node_id']
        parent = [prior]
        if name == 'delete':
            store.efg_add_node('update', parent, [], [])
    store.rsg_add_node('only-' + group + '-' + name, 'Candidate-local resource')
    store.efg_add_node(name, parent, [], [])
    task.output_dir.mkdir(parents=True, exist_ok=True)
    (task.output_dir / 'opencode.log').write_text('Deterministic candidate')
    return (1 if name == 'users' else 0), None


def group():
    summary, tasks = variables.discover_dynamic_success_tasks()
    for task in tasks:
        write_json(task.output_dir / 'variables.json', {
            'variables': [], 'bindings': [], 'analyzed_efg_nodes': list(task.efg_testsuites),
        })
        (task.output_dir / 'opencode_variable.log').write_text('Deterministic variables')
    write_json(variables.VARIABLE_RUN_FILE, {'status': 'ok'})
    prepare_setup_inputs(variables.DYNAMIC_RUN_FILE)
    updated, resumed = variables.discover_dynamic_success_tasks()
    assert resumed == tasks
    setup_suites = [row['suite'] for row in updated['completed'] if row['status'] == 'setup']
    manifest = prepare()
    suites = PIPELINE / 'DataGathering/output/testsuites'
    plan = EFGExecutionPlan.load(graphs.OUTPUT_DIR, suites)
    for name in setup_suites:
        assert dynamic_artifacts(suites / name)['result'].is_file()
        assert name in manifest['normal']
        assert all(item.role == 'setup' for item in plan.executions if item.testsuite == name)
    for suite in manifest['normal']:
        suite = suites / suite
        setups = expected_setup_executions(suite)
        if setups:
            expected = dynamic_artifacts(suites / setups[0]['testsuite'])['source_dir']
            assert expected.is_dir() and str(expected.parent) in build_prompt(1, suite)
            redirects = ROOT / 'fixture-redirects.json'
            write_json(redirects, {'setup_executions': [{**item, 'variables_redirect': {}} for item in setups]})
            validate_variables_redirect(redirects, suite)
    print(json.dumps({'plan': [[item.testsuite, item.role] for item in plan.executions],
                      'normal': manifest['normal'], 'setup_suites': setup_suites}))


if __name__ == '__main__':
    if sys.argv[1] == 'group':
        group()
    else:
        fixture()
        plan = graphs.StaticDagPlan(graphs.DAG_FILE, graphs.INPUT_DIR, graphs.OUTPUT_DIR)
        output = PIPELINE / 'MultiPartition/output'
        resumed = (output / 'partition.json').is_file()
        with patch.object(partition, 'run_agent', agent):
            state = asyncio.run(partition.partition(plan, output, 2, 'fixture/model', 3))
        assert state['groups'][0]['executions'] == ['projects', 'update']
        assert state['groups'][1]['executions'] == ['users', 'projects', 'update', 'delete']
        assert state['metrics']['repetition'] == .5 and state['metrics']['imbalance'] == 1 / 3
        assert state['unresolved'] == ['unassigned'] and state['complete']
        assert load_json(output / 'attempts/users/output/result.json')['opencode_returncode'] == 1
        if resumed:
            assert not attempts
        else:
            assert attempts == {'projects': 2, 'users': 1, 'update': 3, 'delete': 1, 'unassigned': 6}
        print(json.dumps(state['metrics']))
