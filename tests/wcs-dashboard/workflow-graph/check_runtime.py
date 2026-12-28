"""Full preview topology with current-invocation native state overlays."""
from copy import deepcopy

from playwright.sync_api import expect
from wcs_dashboard.workflow_views import snapshot


def check_runtime(page, data, definition, observe, fit):
    print('[场景] 完整运行图：尚未执行节点、状态配色、原地刷新、重复子流程清空旧进度。', flush=True)
    original = data.copy()
    scan, final = definition['children']
    endpoint, frontend = scan['children']
    root = {'id': 'user-flow', 'key': 'user-flow', 'kind': 'flow', 'parent_id': None,
            'definition_key': definition['key'], 'title': definition['title'], 'state_type': 'RUNNING'}
    graph = {'root': None, 'scopes': [], 'nodes': [], 'edges': []}
    data.update(definition=definition, graph=graph)
    scan_card = page.locator('.runtime-workflow[data-node-key$="flows.py:scan"]')
    final_card = page.locator('.runtime-workflow[data-node-key$="flows.py:finalize"]')
    endpoint_task = scan_card.locator('.mini-task[data-task-id$="flows.py:endpoint_multi"]')
    frontend_task = scan_card.locator('.mini-task[data-task-id$="flows.py:frontend_multi"]')

    def refresh():
        page.locator('nav.tabs').get_by_role('button', name='刷新', exact=True).click()

    def flow(identity, child, created):
        return {'task_run_id': identity+'-wrapper', 'child_flow_run_id': identity,
                'key': identity+'-wrapper', 'scope_id': 'user-flow', 'kind': 'flow',
                'definition_key': child['key'], 'title': child['title'], 'state_type': 'RUNNING',
                'created': created, 'progress': [], 'run_count': 1}

    def task(identity, child, state, progress=None, owner='scan-1'):
        return {'task_run_id': identity, 'key': identity, 'scope_id': owner, 'kind': 'task',
                'definition_key': child['key'], 'title_key': child.get('title_key'),
                'state_type': state, 'progress': progress or [], 'run_count': 1}

    try:
        # Even before Prefect has created the root or its child records, the
        # complete definition is visible without pretending it has executed.
        observe()
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        expect(page.locator('.mini-task')).to_have_count(3)
        expect(scan_card).to_have_attribute('data-state', 'NOT_STARTED')
        expect(final_card).to_have_attribute('data-state', 'NOT_STARTED')
        expect(endpoint_task).to_be_disabled()
        fit('runtime-not-started')

        graph.update(root='user-flow', scopes=[root])
        scan_run = flow('scan-1', scan, '2026-11-01T10:00:00Z')
        scan_run['title'] = '第一次扫描'
        scan_scope = {**root, 'id': 'scan-1', 'key': 'scan-1', 'parent_id': 'user-flow',
                      'definition_key': scan['key'], 'title': '第一次扫描'}
        graph['scopes'].append(scan_scope)
        endpoint_run = task('endpoint-1', endpoint, 'RUNNING', [
            {'phase': 'scan', 'completed': 83, 'total': 100, 'percent': 83}])
        graph['nodes'] = [scan_run, endpoint_run]
        refresh()
        expect(endpoint_task).to_contain_text('83 / 100')
        expect(scan_card).to_have_attribute('data-state', 'RUNNING')
        expect(frontend_task).to_have_attribute('data-state', 'NOT_STARTED')
        expect(final_card).to_have_attribute('data-state', 'NOT_STARTED')
        scan_card.evaluate('node=>node.__retained=true')
        assert scan_card.evaluate('node=>getComputedStyle(node).boxShadow') != 'none'
        graph['nodes'].append(task('frontend-1', frontend, 'COMPLETED'))
        refresh()
        expect(frontend_task.locator('.badge')).to_have_attribute('data-tone', 'completed')
        expect(endpoint_task.locator('.badge')).to_have_attribute('data-tone', 'good')
        blue = frontend_task.locator('.badge').evaluate('node=>getComputedStyle(node).color')
        green = endpoint_task.locator('.badge').evaluate('node=>getComputedStyle(node).color')
        assert blue != green, (blue, green)
        page.wait_for_function('''() => {
            const view = document.querySelector('vflow').getBoundingClientRect();
            return [...document.querySelectorAll('.runtime-workflow')].every(node => {
                const box = node.getBoundingClientRect();
                return box.left >= view.left && box.right <= view.right &&
                       box.top >= view.top && box.bottom <= view.bottom;
            });
        }''')
        fit('runtime-full-progress')
        endpoint_task.click()
        expect(page.locator('.task-inspector')).to_contain_text('83 / 100')
        page.get_by_role('button', name='关闭', exact=True).click()

        # Old TaskRuns remain in Prefect history. A new invocation must show
        # fresh tasks rather than matching old runs globally by definition.
        scan_run['state_type'] = 'COMPLETED'
        endpoint_run['state_type'] = 'COMPLETED'
        new_scan = flow('scan-2', scan, '2026-11-01T10:01:00Z')
        new_scan['title'] = '第二次扫描'
        graph['nodes'].append(new_scan)
        graph['scopes'].append({**scan_scope, 'id': 'scan-2', 'key': 'scan-2', 'title': '第二次扫描'})
        refresh()
        expect(scan_card).to_have_attribute('data-state', 'RUNNING')
        expect(endpoint_task).to_have_attribute('data-state', 'NOT_STARTED')
        expect(frontend_task).to_have_attribute('data-state', 'NOT_STARTED')
        expect(scan_card).not_to_contain_text('83 / 100')
        assert scan_card.evaluate('node=>node.__retained'), 'Stable plan nodes must survive repeated FlowRuns'
        graph['nodes'].append(task('endpoint-2', endpoint, 'RUNNING', [
            {'phase': 'scan', 'completed': 3, 'total': 100, 'percent': 3}], owner='scan-2'))
        refresh()
        expect(endpoint_task).to_contain_text('3 / 100')
        expect(endpoint_task).to_have_attribute('data-native-task-id', 'endpoint-2')
        fit('runtime-new-invocation')

        # Native history remains available as a separate selected scope.
        page.locator('.workflow-execution-tree .tree-label[title="第一次扫描"]').click()
        expect(page.locator('.runtime-workflow')).to_have_count(1)
        expect(endpoint_task).to_contain_text('83 / 100')
        expect(frontend_task).to_have_attribute('data-state', 'COMPLETED')

        # A workflow-level loop uses the same complete control topology even
        # before its repair/body has ever been invoked.
        loop = deepcopy(definition)
        loop.update(loop_body=final['key'], loop_until_key='workflows.refinementComplete')
        data['definition'] = loop
        observe()
        expect(page.locator('.workflow-group')).to_have_count(1)
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        expect(page.locator('[data-control="condition"]')).to_have_count(1)
        expect(page.locator('[data-control="exit"]')).to_have_count(1)
        expect(final_card).to_have_attribute('data-state', 'NOT_STARTED')
        graph['nodes'].append(flow('final-1', final, '2026-11-01T10:02:00Z'))
        refresh()
        expect(final_card).to_have_attribute('data-state', 'RUNNING')
        graph['nodes'].append(flow('scan-3', scan, '2026-11-01T10:03:00Z'))
        refresh()
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        expect(page.locator('[data-control="condition"]')).to_have_count(1)
        expect(endpoint_task).to_have_attribute('data-state', 'NOT_STARTED')
        expect(frontend_task).to_have_attribute('data-state', 'NOT_STARTED')
        fit('runtime-loop-full-plan')
    finally:
        data.clear()
        data.update(original)


def check_parallel(page, data, definition, work, observe, fit):
    print('[场景] 并行区从零展开三个原生 FlowRun，分别展示完整子树和进度。', flush=True)
    original = data.copy()
    assert [child['name'] for child in definition['children'] if child.get('parallel_branch')] == ['branch']
    native = {
        'run_id': 'submission', 'entrypoint': definition['entrypoint'], 'flows': [], 'tasks': [],
        'artifacts': [],
    }

    def flow(identity, name, parent, *, label=None, state='RUNNING'):
        wrapper = identity + '-wrapper'
        native['flows'].append({'run_id': identity, 'name': label or name, 'flow_name': name,
                                'state': state, 'state_type': state, 'parent_task_run_id': wrapper})
        native['tasks'].append({'task_run_id': wrapper, 'flow_run_id': parent, 'name': name,
                                'run_count': 1, 'inputs': {}})

    def scan(identity, parent, completed):
        flow(identity, 'scan', parent)
        native['tasks'].append({'task_run_id': identity + '-task', 'flow_run_id': identity,
                                'name': 'endpoint-multi', 'state_type': 'RUNNING', 'run_count': 1})
        native['artifacts'].append({
            'type': 'progress', 'data': 25 * completed, 'task_run_id': identity + '-task',
            'metadata': {'wcs_progress': f'{{"phase":"scan","completed":{completed},"total":4}}'},
        })

    def refresh():
        data.update(snapshot(work, native))
        page.locator('nav.tabs').get_by_role('button', name='刷新', exact=True).click()

    def group(identity):
        return page.locator(f'.workflow-group[data-group-id$="flows.py:branch::{identity}-wrapper"]')

    def group_scan(identity):
        return page.locator(f'.runtime-workflow[data-node-key$="flows.py:scan::{identity}-wrapper"]')

    region = page.locator('.workflow-group[data-parallel-region]')
    try:
        data.update(snapshot(work, native))
        observe()
        expect(region).to_contain_text('0 个分支')
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        flow('user-flow', 'parallel', 'submission')
        flow('one', 'branch', 'user-flow', label='group-1', state='COMPLETED')
        flow('two', 'branch', 'user-flow', label='group-2')
        scan('scan-1', 'one', 4)
        scan('scan-2', 'two', 1)
        refresh()
        expect(region).to_contain_text('2 个分支')
        expect(group('one')).to_have_attribute('data-state', 'COMPLETED')
        expect(group('two')).to_have_attribute('data-state', 'RUNNING')
        expect(group_scan('one')).to_contain_text('4 / 4')
        expect(group_scan('two')).to_contain_text('1 / 4')
        group_scan('one').evaluate('node=>node.__retained=true')

        flow('three', 'branch', 'user-flow', label='group-3', state='CANCELLED')
        refresh()
        expect(region).to_contain_text('3 个分支')
        expect(group('three')).to_contain_text('group-3')
        expect(group_scan('three')).to_have_attribute('data-state', 'NOT_STARTED')
        expect(group_scan('three')).to_have_count(1)
        expect(page.locator('.runtime-workflow')).to_have_count(8)
        assert group_scan('one').evaluate('node=>node.__retained')
        page.wait_for_function('''() => {
            const branches = [...document.querySelectorAll('.workflow-group[data-group-id*=":branch::"]')]
                .map(node => node.querySelector('.workflow-group-frame').getBoundingClientRect())
                .sort((a, b) => a.left - b.left);
            return branches.length === 3 && branches.every((box, i) =>
                i === 0 || box.left > branches[i-1].right && Math.abs(box.top - branches[0].top) < 1);
        }''')
        for _ in range(5):
            page.get_by_role('button', name='缩小', exact=True).click()
        expect(region).to_have_count(1)
        expect(group('three')).to_have_count(1)
        page.get_by_role('button', name='适应视图', exact=True).click()
        fit('runtime-parallel-region')
        retry_label = '重试此组'
        expect(group('three').get_by_role('button', name=retry_label, exact=True)).to_be_visible()
        expect(group('one').get_by_role('button', name=retry_label, exact=True)).to_have_count(0)
        page.locator('.workflow-execution-tree .tree-label[title="group-3"]').click()
        retry = page.locator('.section-heading').get_by_role('button', name=retry_label, exact=True)
        expect(retry).to_be_visible()
        fit('runtime-retry-cancelled-group')
        retry_url = '**/branches/three/retry'
        page.route(retry_url, lambda route: route.fulfill(json={'run_id': 'retry-three'}))
        try:
            with page.expect_request(retry_url) as submitted:
                retry.click()
            assert submitted.value.method == 'POST'
        finally:
            page.unroute(retry_url)
        page.locator('.workflow-execution-tree .tree-label[title="group-2"]').click()
        expect(region).to_have_count(0)
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        expect(page.locator('.runtime-workflow').first).to_contain_text('1 / 4')
    finally:
        data.clear()
        data.update(original)
