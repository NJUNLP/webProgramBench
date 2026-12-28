"""Project current native Prefect records, never replay progress events."""
import json
from uuid import UUID

from prefect.client.schemas.filters import LogFilter
from prefect.client.schemas.sorting import LogSort
from wcs_exp.prefect_config import client
from wcs_exp.workflow import PARALLEL_RETRY_STATES, _tree

from . import catalog


def snapshot(cwd, data):
    definitions = list(catalog.walk(catalog.tasks(cwd)))
    definition = next((item for item in definitions if item.get('entrypoint') == data.get('entrypoint')), {})
    if not definition and data.get('entrypoint'):
        definition = catalog.definition(cwd, data['entrypoint'])
    metadata = list(catalog.walk([definition])) if definition else []
    task_metadata = {item['task_key']: item for item in metadata if item.get('task_key')}
    parallel_children = {
        item.get('key'): {child['key'] for child in item.get('children', []) if child.get('parallel_branch')}
        for item in metadata if any(child.get('parallel_branch') for child in item.get('children', []))
    }
    parallel = {node['entrypoint']: node['name'] for node in metadata
                if node.get('parallel_branch') and node.get('entrypoint')}

    flows, tasks = data.get('flows', []), data.get('tasks', [])
    native_tasks = {task['task_run_id']: task for task in tasks}
    children = {}
    for flow in flows:
        owner = native_tasks.get(flow.get('parent_task_run_id'))
        if owner:
            children.setdefault(owner['flow_run_id'], []).append(flow)
    projected, hidden_flows, hidden_tasks = {}, set(), set()
    for flow in flows:
        name = parallel.get(flow.get('parameters', {}).get('entrypoint'))
        if not name or not flow.get('parent_task_run_id'):
            continue
        business = next((child for child in children.get(flow['run_id'], [])
                         if child.get('flow_name') == name), None)
        if business:
            hidden_flows.add(business['run_id'])
            hidden_tasks.add(business['parent_task_run_id'])
        projected[flow['run_id']] = {
            **flow, 'run_id': business['run_id'] if business else flow['run_id'],
            'flow_name': name, 'attempt_run_id': flow['run_id'],
        }
    flows = [projected.get(flow['run_id'], flow) for flow in flows
             if flow['run_id'] not in hidden_flows]
    tasks = [task for task in tasks if task['task_run_id'] not in hidden_tasks]

    def display(record, kind):
        matched = task_metadata.get(record.get('task_key')) if kind == 'task' else None
        if matched is None:
            name = record.get('flow_name') or record['name']
            matched = next((item for item in sorted(metadata, key=lambda item: len(item.get('name', '')), reverse=True)
                if item.get('kind') == kind and item.get('name') and
                (name == item['name'] or name.startswith(item['name'] + '-'))), {})
        return {'definition_key': matched.get('key'), **{key: matched[key] for key in
            ('title', 'description', 'title_key', 'description_key', 'icon', 'loop_until_key',
             'loop_body', 'retryable', 'refinable') if key in matched}}
    phases, flow_phases = {}, {}
    for artifact in sorted(data.get('artifacts', []), key=lambda a: a.get('updated', ''), reverse=True):
        if artifact['type'] != 'progress':
            continue
        record = artifact.get('metadata', {})
        try:
            progress = json.loads(record.get('wcs_progress', '{}'))
        except (ValueError, TypeError):
            progress = {}
        phase = progress.get('phase') or artifact.get('description') or 'progress'
        key = (phase, record.get('attempt'))
        owner = artifact.get('task_run_id') or artifact.get('flow_run_id')
        target = phases if artifact.get('task_run_id') else flow_phases
        target.setdefault(owner, {}).setdefault(
            key, {**progress, 'phase': phase, 'percent': artifact['data'], 'updated': artifact.get('updated')})
    flows_by_id = {flow['run_id']: flow for flow in flows}
    tasks_by_id = {task['task_run_id']: task for task in tasks}
    flow_display = {identity: display(flow, 'flow') for identity, flow in flows_by_id.items()}
    wrappers, branch_attempts = {}, {}
    for flow in sorted(flows, key=lambda item: item.get('created', '')):
        slot = flow.get('parent_task_run_id')
        if not slot:
            continue
        wrappers[slot] = flow
        parent = tasks_by_id.get(slot, {}).get('flow_run_id')
        parent_key = flow_display.get(parent, {}).get('definition_key')
        if flow_display[flow['run_id']]['definition_key'] in parallel_children.get(parent_key, ()):
            branch_attempts.setdefault(slot, []).append({
                'id': flow['run_id'], 'run_id': flow.get('attempt_run_id', flow['run_id']),
                'state_type': flow.get('state_type'), 'state': flow.get('state'),
                'message': flow.get('state_message'), 'name': flow['name'],
            })
    retry_branches = {
        slot: history[-1]['run_id']
        for slot, history in branch_attempts.items()
        if flow_display[history[-1]['id']].get('retryable')
        and history[-1]['state_type'] in PARALLEL_RETRY_STATES
    }
    refine_branches = {
        slot: history[-1]['run_id']
        for slot, history in branch_attempts.items()
        if flow_display[history[-1]['id']].get('refinable')
        and history[-1]['state_type'] == 'COMPLETED'
    }
    scopes = []
    for flow in flows:
        if flow['run_id'] == data['run_id']:
            continue
        parent = tasks_by_id.get(flow.get('parent_task_run_id'), {}).get('flow_run_id')
        parent_key = flow_display.get(parent, {}).get('definition_key')
        labels = flow_display[flow['run_id']]
        if labels['definition_key'] in parallel_children.get(parent_key, ()):
            labels['title'] = flow['name']
            labels.pop('title_key', None)
            slot = flow['parent_task_run_id']
            history = branch_attempts[slot]
            labels['branch_attempts'] = history
            if history[-1]['id'] == flow['run_id']:
                labels['retry_branch_id'] = retry_branches.get(slot)
                labels['refine_branch_id'] = refine_branches.get(slot)
        scopes.append({**flow, 'id': flow['run_id'], 'key': flow['run_id'], 'kind': 'flow',
                       'parent_id': parent if parent != data['run_id'] else None,
                       'progress': list(flow_phases.get(flow['run_id'], {}).values()),
                       'iteration': flow.get('parameters', {}).get('iteration'),
                       'title': flow['name'], **labels})
    root = next((scope['id'] for scope in scopes if not scope['parent_id']), None)
    nodes, edges = [], []
    for task in tasks:
        identity = task['task_run_id']
        if task['flow_run_id'] == data['run_id'] and identity in wrappers:
            continue  # WCS's submission wrapper is not a user task.
        current = {}
        for (phase, attempt), value in phases.get(identity, {}).items():
            if attempt is None or attempt == str(task['run_count']):
                current.setdefault(phase, value)
        progress = list(current.values())
        child = wrappers.get(identity)
        labels = flow_display[child['run_id']] if child else display(task, 'task')
        node = {**task, 'key': identity, 'kind': 'flow' if child else 'task',
                'scope_id': task['flow_run_id'], 'title': task['name'],
                **labels, 'progress': progress}
        if child:
            node.update(child_flow_run_id=child['run_id'], state=child['state'],
                        progress=list(flow_phases.get(child['run_id'], {}).values()),
                        iteration=child.get('parameters', {}).get('iteration'),
                        state_type=child.get('state_type'), run_count=child.get('run_count', task['run_count']))
        if identity in branch_attempts:
            node.update(branch_attempts=branch_attempts[identity],
                        retry_branch_id=retry_branches.get(identity),
                        refine_branch_id=refine_branches.get(identity))
        nodes.append(node)
        for values in task.get('inputs', {}).values():
            for value in values:
                source = value.get('id') if value.get('input_type') == 'task_run' else (
                    flows_by_id.get(value.get('id'), {}).get('parent_task_run_id')
                    if value.get('input_type') == 'flow_run' else None)
                if source and source != identity:
                    edges.append({'source': source, 'target': identity})
    known = {node['task_run_id'] for node in nodes}
    edges = list({(edge['source'], edge['target']): edge for edge in edges
                  if edge['source'] in known and edge['target'] in known}.values())
    return {**data, 'definition': definition, 'parallel_groups': [items[-1] for items in branch_attempts.values()],
            'graph': {'nodes': nodes, 'edges': edges, 'scopes': scopes, 'root': root}}


def logs(run_id, settings, *, offset=0, limit=100):
    with client(settings) as connection:
        root = connection.read_flow_run(UUID(run_id))
        flows, _ = _tree(connection, root)
        # Bound the query to this run tree's lifetime so Prefect can use its
        # flow_run_id/timestamp index instead of scanning unrelated history.
        earliest = min(flow.created for flow in flows.values())
        log_filter = LogFilter(flow_run_id={'any_': list(flows)}, timestamp={'after_': earliest})
        rows = connection.read_logs(log_filter=log_filter, sort=LogSort.TIMESTAMP_DESC,
                                    offset=offset, limit=limit)
    return {'logs':[{'id':str(row.id),'time':row.timestamp.isoformat(), 'level':row.level,
                     'message':row.message, 'task_run_id':str(row.task_run_id) if row.task_run_id else None}
                    for row in reversed(rows)],
            'offset':offset, 'next_offset':offset+len(rows) if len(rows)==limit else None}
