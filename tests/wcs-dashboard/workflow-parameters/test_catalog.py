from pathlib import Path
import shutil

from wcs_dashboard.catalog import tasks, walk


import pytest

@pytest.fixture(autouse=True)
def model_settings(tmp_path):
    from wcs_cli import Settings
    from wcs_cli.settings import invocation_settings
    (tmp_path/'experiments').mkdir(exist_ok=True)
    shutil.copyfile(Path(__file__).parent/'inputs/models.yaml',tmp_path/'experiments/models.yaml')
    token=invocation_settings.set(Settings(tmp_path, {}))
    try:
        yield
    finally:
        invocation_settings.reset(token)


def test_native_nested_options_keep_defaults_and_independent_owners(tmp_path):
    (tmp_path/'workflows').mkdir()
    shutil.copyfile(Path(__file__).parent/'inputs/flows.py', tmp_path/'workflows/flows.py')
    root, = tasks(tmp_path)
    fields={field['key']:field for field in root['fields']}
    assert set(fields)=={'endpoint','frontend','graph'}
    for stage in fields:
        field=fields[stage]
        assert field['node']=='flows.py:'+stage
        children={f['key']:f for f in field['fields']}
        assert children['model']['widget']=='model'
        assert children['indices']['nullable'] and children['indices']['default'] is None
    graph=next(item for item in root['children'] if item['key']=='flows.py:graph')
    assert graph['after']==['flows.py:endpoint','flows.py:frontend']
    endpoint=root['children'][0]
    assert endpoint['children'][1]['after']==[endpoint['children'][0]['key']]
    assert endpoint['fields'][0]['key']=='options' and endpoint['fields'][0]['fields']==fields['endpoint']['fields']


def test_judge_prefers_exact_model_alias_and_first_provider(tmp_path):
    from wcs_cli import current_settings
    from wcs_exp.models import resolve
    from wcs_recipe.yaml_io import dump_yaml
    from workflows.llm.openrouter import default_model

    providers = {'near-match': {'models': {'deepseek-direct-preview': {}, 'deepseek-think': {}}},
                 'first-exact': {'models': {'deepseek-direct': {'modelID': 'example-first'}}},
                 'second-exact': {'models': {'deepseek-direct': {'modelID': 'example-second'}}}}
    (tmp_path / 'experiments/models.yaml').write_text(dump_yaml({'providers': providers}))
    definition = {'models': ['deepseek-direct-preview', 'deepseek-think', 'deepseek-direct']}
    experiment = tmp_path / 'experiment.yaml'
    experiment.write_text(dump_yaml(definition))
    repo = Path(__file__).resolve().parents[3]
    roots = [item for item in tasks(repo) if item['name'] in
             ('judge-pipeline', 'multi-judge', 'multi-golden-judge')]
    assert len(roots) == 3
    for root in roots:
        stage = next(node for node in walk([root]) if node['name'] == 'execute-judge-testsuite')
        model = next(field for field in stage['fields'] if field['key'] == 'model')
        options = {'preferred': model['suggest'], 'index': model['model_index']}
        assert default_model(tmp_path, **options) == 'first-exact/deepseek-direct'
        assert default_model(tmp_path, 'deepseek-think', **options) == 'near-match/deepseek-think'
    assert resolve(definition, current_settings()).providers['first-exact']['models']['deepseek-direct'][
        'modelID'] == 'example-first'
    definition['models'].pop()
    experiment.write_text(dump_yaml(definition))
    assert default_model(tmp_path, **options) == 'near-match/deepseek-think'


def test_builtin_export_is_discovered_before_workspace_preparation():
    repo = Path(__file__).resolve().parents[3]
    root = next(item for item in tasks(repo) if item['name'] == 'testsuite-generate')
    initial = root['children'][0]
    children = initial['children']
    exported = next(item for item in children if item['name'] == 'testsuite-export-inputs')
    preparation = next(item for item in children if item['name'] == 'testsuite-static-prepare')
    assert preparation['after'] == [exported['key']]
    assert not exported['top_level']
    service, = exported['fields']
    assert service['default'] is None and service['nullable']
    assert 'suggest' not in service
    assert service['widget'] == 'service' and service['advanced']
    assert service['label_key'] == 'fields.website_service'
    execute, copy = exported['children']
    assert execute['kind'] == copy['kind'] == 'task'
    assert copy['after'] == [execute['key']]
    field = next(field for field in initial['fields'] if field['key'] == 'export')
    assert field['node'] == exported['key']
    nested, = field['fields']
    for key in ('key', 'default', 'widget', 'advanced', 'label_key', 'suggest'):
        assert nested.get(key) == service.get(key)


def test_parallel_static_analysis_has_one_prior_and_stage_owned_settings():
    repo = Path(__file__).resolve().parents[3]
    parallel = next(node for node in walk(tasks(repo)) if node['name'] == 'testsuite-multi-static-analysis')
    prior, analysis = parallel['children']
    assert prior['name'] == 'testsuite-multi-project-prior'
    assert analysis['after'] == [prior['key']]
    assert not analysis['fields']
    assert [child['name'] for child in analysis['children']] == [
        'testsuite-endpoint', 'testsuite-frontend', 'testsuite-topograph',
    ]
    fields = {field['key']: field for field in parallel['fields']}
    assert {name: field['node'] for name, field in fields.items()} == {
        'prior': prior['key'],
        **dict(zip(('endpoint', 'frontend', 'topograph'), (child['key'] for child in analysis['children']))),
    }


def test_builtin_workflows_have_homogeneous_children_and_stage_owned_settings():
    repo=Path(__file__).resolve().parents[3]
    definitions=list(walk(tasks(repo)))
    from AutoTestSuite.shared.lib_defaults import ENDPOINT_WORKERS, FRONTEND_WORKERS, TOPOGRAPH_WORKERS
    root=next(item for item in definitions if item.get('name')=='testsuite-static-analysis')
    fields={field['key']:field for field in root['fields']}
    assert set(fields)=={'prior','endpoint','frontend','topograph'}
    for stage, workers in (('endpoint',ENDPOINT_WORKERS),('frontend',FRONTEND_WORKERS),('topograph',TOPOGRAPH_WORKERS)):
        field=fields[stage]
        children={f['key']:f for f in field['fields']}
        assert children['workers']['default']==workers==50
        assert field['node']==f'testsuite/static_analysis.py:{stage}'
        assert {'model','workers','force','dry_run','service','pipeline'}<=set(children)
        leaf=next(item for item in root['children'] if item['key']==field['node'])
        if stage in ('endpoint','frontend'):
            assert leaf['after']==['testsuite/static_analysis.py:prior']
        assert leaf['fields'][0]['key']=='options'
        assert leaf['fields'][0]['fields']==field['fields']
    prior_children={f['key']:f for f in fields['prior']['fields']}
    assert {'model','force','dry_run','service','pipeline'} <= set(prior_children)
    assert 'workers' not in prior_children and 'indices' not in prior_children
    assert fields['prior']['node']=='testsuite/static_analysis.py:prior'
    for definition in definitions:
        if definition['kind']=='flow':
            assert len({child['kind'] for child in definition.get('children',[])})<=1
            def check_categories(fields):
                for field in fields:
                    if 'fields' in field:
                        check_categories(field['fields'])
                    else:
                        if field['key'] == 'workers':
                            assert field['default'] == 50, field
                        primary = (
                            field.get('widget') in ('model', 'infer', 'testsuite', 'recipe', 'generation_task', 'infer_image')
                            or field.get('label_key') in ('fields.workers', 'fields.force',
                                                          'fields.inference_timeout_seconds', 'multi_workflows.groups',
                                                          'inference.includeEndpoints', 'inference.includeDatabaseContracts')
                        )
                        if field.get('label_key') in ('inference.includeEndpoints', 'inference.includeDatabaseContracts'):
                            assert field['default'] is True, field
                        if field.get('label_key') == 'fields.enabled':
                            assert field['key'] == 'enabled' and field['advanced'] in (True, False), field
                        else:
                            assert field['advanced'] is not primary,field
            check_categories(definition.get('fields',[]))
    topology=next(item for item in definitions if item.get('name')=='testsuite-topograph')
    missing,cycles=topology['children']
    assert missing['name']=='topograph-missing-provider' and cycles['name']=='topograph-cycles'
    assert cycles['after']==[missing['key']]
    assert missing['loop_until_key']=='workflows.missingComplete'
    assert cycles['loop_until_key']=='workflows.cyclesComplete'
    dynamic=next(item for item in definitions if item.get('name')=='testsuite-dynamic-analysis')
    options={field['key']:field for field in dynamic['fields']}
    assert set(options)=={'graphs','variables'}
    for phase in options:
        field=options[phase]
        leaf=next(item for item in dynamic['children'] if item['key']==field['node'])
        assert leaf['fields'][0]['fields']==field['fields']
        assert {item['key'] for item in field['fields']}==({'model','service','pipeline','restart','unchanged_rounds'} if phase=='graphs' else {'model','service','pipeline','restart'})
    assert dynamic['children'][1]['after']==[dynamic['children'][0]['key']]
    graph_fields={item['key']:item for item in options['graphs']['fields']}
    assert graph_fields['unchanged_rounds']['default']==3 and graph_fields['unchanged_rounds']['advanced']
    assert dynamic['children'][1]['children'][0]['loop_until_key']=='workflows.variablesComplete'
    refiner=next(item for item in definitions if item.get('name')=='testsuite-refine-suites')
    assert refiner['children'][0]['loop_until_key']=='workflows.refineSuitesComplete'
    gathering=next(item for item in definitions if item.get('name')=='testsuite-data-gathering')
    assert [child['name'] for child in gathering['children']]==[
        'testsuite-gather-prepare','testsuite-gather-suites','testsuite-gather-auth','testsuite-gather-data']
    for field in gathering['fields'][1:]:
        children={item['key']:item for item in field['fields']}
        assert children['workers']['default']==50
        assert not children['model']['advanced'] and not children['force']['advanced']
        assert children['service']['advanced'] and children['pipeline']['advanced']


def test_parallel_generation_discovers_task_entry_and_stage_parameters():
    repo = Path(__file__).resolve().parents[3]
    root = next(row for row in tasks(repo, 'task') if row['name'] == 'multi-generate')
    assert root['key'] == 'tasks/multi-generate.py:run'
    setup, pipeline = root['children']
    recipe, = setup['fields']
    assert recipe['widget'] == 'recipe' and recipe['experiment_role'] == 'multi-analysis'
    assert recipe['recipe_purpose'] == 'generate'
    analysis, group, report = pipeline['children']
    assert group['after'] == [analysis['key']] and report['after'] == [group['key']]
    partition = next(row for row in analysis['children'] if row['name'] == 'testsuite-multi-partition')
    groups = next(field for field in partition['fields'] if field['key'] == 'groups')
    assert groups['default'] == 2 and not groups['advanced']
    refine = next(node for node in walk([group]) if node['name'] == 'testsuite-refine-loop')
    assert refine['loop_until_key'] == 'workflows.parallelRefinementComplete'


def test_three_pipeline_roots_and_existing_checkpoint_maintenance():
    repo = Path(__file__).resolve().parents[3]
    roots = tasks(repo, 'experiment')
    assert {root['key'] for root in roots} == {
        'pipelines/generate.py:run', 'pipelines/infer.py:run', 'pipelines/judge.py:run', 'testsuite/maintenance.py:restore'}
    expected = {
        'testsuite-generate': ['testsuite-initial-generation', 'testsuite-snapshot', 'testsuite-refine-loop', 'publish-testsuite'],
        'infer-pipeline': ['configure-infer-security', 'configure-infer-network-policy', 'configure-infer-model', 'prepare-inference-inputs', 'prepare-inference-task', 'execute-inference', 'collect-inference-result'],
        'judge-pipeline': ['prepare-judge-session', 'restore-judge-sandbox', 'configure-infer-security', 'configure-judge-models', 'bind-judge-website', 'start-judge-application', 'prepare-judge-package', 'execute-judge-testsuite', 'release-judge-runtime'],
    }
    for root in roots:
        if root['name'] == 'testsuite-restore-checkpoint':
            assert [node['name'] for node in root['children']] == ['restore-data-gathering-checkpoint']
            fields = {field['key']: field for field in root['fields']}
            assert fields['checkpoint']['widget'] == 'file'
            assert fields['checkpoint']['default'] == 'original'
            continue
        children = root['children']
        assert [child['name'] for child in children] == expected[root['name']]
        if root['name']=='infer-pipeline':
            execution=next(child for child in children if child['name']=='execute-inference')
            timeout=next(field for field in execution['fields'] if field['key']=='timeout_seconds')
            assert timeout['default']==21600 and timeout['type']=='integer' and not timeout['advanced']
            assert timeout['label_key']=='fields.inference_timeout_seconds'
        assert all(not item['top_level'] for item in walk(children))
        assert children[0]['after'] == []
        for previous, child in zip(children, children[1:]):
            assert child['after'] == [previous['key']]
        fields = {field['node']: field for field in root['fields'] if field.get('node')}
        assert set(fields) <= {child['key'] for child in children}
        # The native child signature remains the sole source of types/defaults.
        for child in children:
            if child['key'] not in fields:
                continue
            def business_fields(items):
                # Prefect adds position and signature titles to function fields;
                # Pydantic generates titles for the same fields inside a model.
                return [{key: business_fields(value) if key == 'fields' else value
                         for key, value in item.items() if key not in ('title', 'label', 'position')}
                        for item in items]
            selected = fields[child['key']]
            if 'fields' in selected:
                assert business_fields(selected['fields']) == business_fields(child['fields'])
            else:
                native=next(field for field in child['fields'] if field['key']==selected['key'])
                assert native['widget']==selected['widget'] and native['advanced']==selected['advanced']


def test_refine_condition_belongs_to_outer_loop_and_body_has_both_backups():
    repo = Path(__file__).resolve().parents[3]
    definitions = list(walk(tasks(repo)))
    loop = next(node for node in definitions if node['name'] == 'testsuite-refine-loop')
    initial, body = loop['children']
    assert initial['name'] == 'testsuite-golden-verification'
    assert loop['loop_until_key'] == 'workflows.refinementComplete'
    assert loop['loop_body'] == body['key']
    assert not body.get('loop_until_key')
    assert [node['name'] for node in body['children']] == [
        'testsuite-refine-suites', 'testsuite-snapshot-refined', 'testsuite-apply-refinement',
        'testsuite-refine-data', 'testsuite-snapshot-data']
    assert sum(node.get('name') == 'testsuite-golden-verification' for node in walk([loop])) == 1
    assert 'verification_options' not in {field['key'] for field in body['fields']}


def test_model_defaults_follow_declaration_order_in_presentation_and_execution(tmp_path):
    import asyncio
    from contextlib import asynccontextmanager
    from unittest.mock import patch
    from wcs_dashboard.catalog import presentation
    from workflows.llm.openrouter import default_model
    from workflows.testsuite import static_analysis, dynamic_analysis

    shutil.copyfile(Path(__file__).parent/'inputs/experiment.yaml',tmp_path/'experiment.yaml')
    models=presentation(tmp_path,tmp_path,choices=[])['models']
    assert [model['value'] for model in models]==[
        'z-model','a-model','first-in-second-provider']
    expected='z-first/'+models[0]['value']
    assert default_model(tmp_path)==expected
    assert default_model(tmp_path,'a-second/first-in-second-provider')=='a-second/first-in-second-provider'
    from workflows.testsuite.verification import ExecutionOptions, EXECUTION_MODEL_INDEX
    assert EXECUTION_MODEL_INDEX == ExecutionOptions.model_fields['model'].json_schema_extra['model_index'] == 1
    assert default_model(tmp_path, index=EXECUTION_MODEL_INDEX) == 'z-first/'+models[1]['value']
    assert default_model(tmp_path, 'first-in-second-provider', index=EXECUTION_MODEL_INDEX) == 'a-second/first-in-second-provider'

    @asynccontextmanager
    async def execution(*args):
        yield tmp_path,str(tmp_path),{'endpoint':'endpoint-control','frontend':'frontend-control'}

    def stages(directory,model,*args):
        return {'model':model}

    with patch.object(static_analysis,'_execution',execution), \
         patch.object(static_analysis,'_execute_stages',stages), \
         patch.object(static_analysis,'get_run_logger',lambda:None):
        for stage in ('endpoint','frontend'):
            result=asyncio.run(static_analysis._run(str(tmp_path),None,[stage],'ground/ground',
                'AutoTestSuite',{}, {},False,False))
            assert result['model']==expected

    calls=[]
    def execute(directory,service,argv,**kwargs):
        calls.append(argv)
        return {}
    with patch.object(static_analysis.execute,'fn',execute), \
         patch.object(static_analysis,'_reply',lambda *args,**kwargs:{}), \
         patch.object(dynamic_analysis,'_reply',lambda *args,**kwargs:{}):
        static_analysis._topograph_execute(str(tmp_path),static_analysis.TopographOptions(),
                                          tmp_path,str(tmp_path),'control')
        for action in ('graphs','variables'):
            dynamic_analysis._invoke(str(tmp_path),dynamic_analysis.DynamicOptions(),
                                     tmp_path,str(tmp_path),'control',action)
    assert len(calls)==3
    assert all(argv[argv.index('--model')+1]==expected for argv in calls)

    # The actual golden command (including its login preparation) receives
    # the same second-model default shown by native fields and the Dashboard.
    from workflows.testsuite import verification
    (tmp_path/'config.yaml').write_text('{}\n')
    with patch.object(verification,'_location',lambda *args:(tmp_path,str(tmp_path))), \
         patch.object(verification,'database_configuration',lambda *args:None), \
         patch.object(verification.maintenance,'command',lambda *args:args[-1]):
        assert verification.execute_task.fn(str(tmp_path),ExecutionOptions(),'remote','control') == ['--model','z-first/'+models[1]['value']]
        assert verification.execute_task.fn(str(tmp_path),ExecutionOptions(model='first-in-second-provider'),'remote','control') == ['--model','a-second/first-in-second-provider']


def test_second_model_spans_providers_and_needs_selection_if_absent(tmp_path):
    import pytest
    from wcs_recipe.yaml_io import load_yaml, dump_yaml
    from workflows.llm.openrouter import default_model

    path=tmp_path/'experiment.yaml'
    shutil.copyfile(Path(__file__).parent/'inputs/experiment.yaml',path)
    experiment=load_yaml(path)
    experiment['models'].remove('a-model')
    path.write_text(dump_yaml(experiment))
    assert default_model(tmp_path,index=1)=='a-second/first-in-second-provider'
    experiment['models'].remove('first-in-second-provider')
    path.write_text(dump_yaml(experiment))
    with pytest.raises(ValueError,match='at least 2 models'):
        default_model(tmp_path,index=1)
    assert default_model(tmp_path,'z-first/z-model',index=1)=='z-first/z-model'
