"""Execute the actual two root flows with harmless native child-flow bodies."""

import asyncio
from functools import wraps
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

SCENE = Path(__file__).resolve().parent
OUT = SCENE / 'output'
REPO = SCENE.parents[2]
sys.path.insert(0, str(REPO))


def main():
    print('[测试] 两个真实顶层入口：子流程顺序、独立参数传递、Prefect 父子与依赖、失败阻断。'
          '启动独立测试 API，业务子流程使用替身，不调用 Docker、模型或当前实验。', flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    os.environ['PREFECT_HOME'] = str(OUT / 'prefect')
    os.environ['PREFECT_SERVER_ANALYTICS_ENABLED'] = 'false'
    os.environ['PREFECT_API_URL'] = ''
    (OUT / 'tmp').mkdir(exist_ok=True)
    os.environ['TMPDIR'] = str(OUT / 'tmp')
    tempfile.tempdir = None
    loading = OUT / 'entrypoint-cwd'
    loading.mkdir(exist_ok=True)
    # Load native file entrypoints from another cwd without inherited imports.
    script = '''import sys
from prefect.flows import load_flow_from_entrypoint
for entrypoint in sys.argv[1:]:
    definition = load_flow_from_entrypoint(entrypoint, use_placeholder_flow=False)
    assert definition.wcs.top_level
    print(definition.name, list(definition.parameters.properties))
'''
    result = subprocess.run([sys.executable, '-c', script,
        *(str(REPO / 'workflows/pipelines' / (name + '.py')) + ':run' for name in ('generate', 'infer', 'judge'))],
        cwd=loading, capture_output=True, text=True)
    (OUT / 'entrypoints.log').write_text(result.stdout + result.stderr)
    assert result.returncode == 0, result.stderr

    from prefect import flow, task
    from prefect.client.orchestration import get_client
    from prefect.testing.utilities import prefect_test_harness
    from wcs_exp.workflow import _tree
    from workflows.pipelines import infer
    from workflows.testsuite import generation

    recorded = []
    failing = None

    @task(persist_result=False)
    def probe(name, directory, values):
        data = json.loads(json.dumps(values, default=lambda value: value.model_dump()))
        recorded.append({'stage': name, 'directory': directory, 'parameters': data})
        print('[阶段]', name, json.dumps(data, ensure_ascii=False), flush=True)
        if name == failing:
            raise RuntimeError('intentional test stage failure')
        return {'stage': name, **({'state':'completed','commit':{'image_id':'test-image'}} if name=='collect-inference-result' else {})}

    def replacement(original):
        if original.isasync:
            @wraps(original.fn)
            async def body(directory, **values):
                return probe(original.name, directory, values)
        else:
            @wraps(original.fn)
            def body(directory, **values):
                return probe(original.name, directory, values)
        return flow(name=original.name, retries=0, persist_result=False)(body)

    export_definition = generation.website_export.run
    modules = [(generation.ground, 'configure'), (generation.website_export, 'run'),
               (generation.static_analysis, 'prepare'),
               (generation.static_analysis, 'run'), (generation.dynamic_analysis, 'prepare'),
               (generation.dynamic_mcp, 'configure'), (generation.dynamic_analysis, 'run'),
               (generation.data_gathering, 'run'),
               (infer.sandbox_security, 'configure'), (infer.network_policy, 'configure'), (infer.infer_models, 'configure'),
               (infer.prepare, 'prepare'), (infer.prepare, 'configure'), (infer.execution, 'run'), (infer.execution, 'collect')]

    def check_tree(state, expected):
        with get_client(sync_client=True) as client:
            root = client.read_flow_run(state.state_details.flow_run_id)
            flows, tasks = _tree(client, root)
        children = sorted((item for item in flows.values() if item.id != root.id), key=lambda item: item.start_time)
        assert len(children) == len(expected)
        by_id = {item.id: item for item in tasks}
        parents = [by_id[item.parent_task_run_id] for item in children]
        assert all(parent.flow_run_id == root.id for parent in parents)
        assert all(task.flow_run_id != root.id for task in tasks if task.name.startswith('probe'))
        for previous, previous_task, current in zip(children, parents, parents[1:]):
            dependency = current.task_inputs['wait_for'][0]
            expected_id = previous.id if dependency.input_type == 'flow_run' else previous_task.id
            assert dependency.id == expected_id, current.task_inputs
        return {'flow_count': len(flows), 'task_count': len(tasks)}

    async def exercise():
        directory = str(OUT / 'experiment')
        state = await generation.run(directory,
            export=generation.Export(service='custom-website/target'),
            static=generation.StaticAnalysis(
                prior={'model': 'test/prior'},
                endpoint={'model': 'test/endpoint', 'workers': 7},
                frontend={'model': 'test/frontend', 'workers': 2},
                topograph={'model': 'test/topograph', 'workers': 3}),
            dynamic=generation.DynamicAnalysis(graphs={'model': 'test/graphs'},
                                             variables={'model': 'test/variables'}),
            gathering=generation.DataGathering(suites={'model':'test/suites','workers':8},
                authentication={'model':'test/auth','workers':2},resources={'model':'test/data','workers':3}),
            return_state=True)
        assert state.is_completed(), state
        assert [item['stage'] for item in recorded] == [getattr(module, name).name for module, name in modules[:8]]
        assert all(item['directory'] == directory for item in recorded)
        assert recorded[1]['parameters'] == {'service':'custom-website/target'}
        static = recorded[3]['parameters']
        assert [static[stage]['model'] for stage in ('prior', 'endpoint', 'frontend', 'topograph')] == [
            'test/prior', 'test/endpoint', 'test/frontend', 'test/topograph']
        assert [static[stage]['workers'] for stage in ('endpoint', 'frontend', 'topograph')] == [7, 2, 3]
        assert recorded[6]['parameters']['graphs']['model'] == 'test/graphs'
        assert recorded[6]['parameters']['variables']['model'] == 'test/variables'
        assert recorded[7]['parameters']['suites']['workers']==8
        assert recorded[7]['parameters']['authentication']['model']=='test/auth'
        assert recorded[7]['parameters']['resources']['model']=='test/data'
        generate_records = list(recorded)
        trees = {'generate': check_tree(state, modules[:8])}
        recorded.clear()
        state = await infer.run(directory,
            security=infer.Security(project='custom-sandbox'),
            models=infer.Models(service='custom-sandbox/agent', model='test/infer'),
            inference=infer.Execution(timeout_seconds=43200),
            policy=infer.Policy(project='custom-policy'), return_state=True)
        assert state.is_completed(), state
        assert [item['stage'] for item in recorded] == [getattr(module, name).name for module, name in modules[8:]]
        assert recorded[0]['parameters'] == {'project': 'custom-sandbox', 'use_workspace_proxy': True}
        assert recorded[1]['parameters'] == {'project': 'custom-policy'}
        assert recorded[2]['parameters'] == {'service': 'custom-sandbox/agent', 'model': 'test/infer'}
        assert recorded[5]['parameters'] == {'service':'sandbox/agent','timeout_seconds':43200}
        trees['infer'] = check_tree(state, modules[8:])
        infer_records = list(recorded)
        # Exercise failure in each root: no downstream configuration/analysis.
        nonlocal failing
        for pipeline, failure, expected in (
            (generation.run, 'testsuite-export-inputs', ['configure-ground-models', 'testsuite-export-inputs']),
            (generation.run, 'testsuite-static-prepare', ['configure-ground-models', 'testsuite-export-inputs', 'testsuite-static-prepare']),
            (infer.run, 'configure-infer-security', ['configure-infer-security']),
        ):
            recorded.clear()
            failing = failure
            state = await pipeline(directory, return_state=True)
            assert state.is_failed(), state
            assert [item['stage'] for item in recorded] == expected
        return {'generate': generate_records, 'infer': infer_records,
                'native_trees': trees, 'failed_stages_stop_downstream': True}

    from contextlib import ExitStack
    with ExitStack() as patches:
        for module, name in modules:
            patches.enter_context(patch.object(module, name, replacement(getattr(module, name))))
        with prefect_test_harness(server_startup_timeout=None):
            result = asyncio.run(exercise())
            from prefect.flows import load_flow_from_entrypoint
            from check_contract import exercise_contract
            task_preparation=load_flow_from_entrypoint(str(REPO/'workflows/infer/prepare.py')+':configure')
            result['public_task_contract']=exercise_contract(OUT,task_preparation)
            from check_infer import exercise_inference
            result['inference_lifecycle']=exercise_inference(OUT)
            from check_export import exercise_export
            result['website_export'] = exercise_export(OUT, export_definition)
            from check_refine import exercise_refine, exercise_verification, exercise_round
            result['refinement'] = asyncio.run(exercise_refine(OUT))
            result['verification'] = {
                'initial': asyncio.run(exercise_verification(OUT)),
                'refined': asyncio.run(exercise_verification(OUT, iteration=2)),
            }
            result['refine_round'] = asyncio.run(exercise_round(OUT))
            from check_restore import exercise_restore
            result['restore'] = asyncio.run(exercise_restore(OUT))
    (OUT / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print('[通过] 生成 8 阶段、推理 7 阶段按序执行；独立黑名单阶段、网站输入导出与拷出、重复执行、失败阻断及原生依赖正确。', flush=True)


if __name__ == '__main__':
    main()
