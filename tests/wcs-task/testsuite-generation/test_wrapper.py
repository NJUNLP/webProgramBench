from inspect import signature
from pathlib import Path
from unittest.mock import patch
import asyncio
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

pytest.importorskip('wcs_task')
from wcs_task import Task
from wcs_cli import Settings
from wcs_cli.settings import invocation_settings
from workflows.tasks import generate as source
from workflows.pipelines import generate as existing
from wcs_dashboard import catalog


def test_reuses_original_parameter_types_defaults_and_graph():
    fields = source.Pipeline.model_fields
    assert set(fields) == set(signature(existing.run.fn).parameters) - {'directory'}
    assert type(source.Pipeline().generation_options) is existing.Generation
    assert type(source.Pipeline().refine) is existing.Refinement
    assert source.Pipeline().generation_options.model_dump() == existing.Generation().model_dump()
    assert source.Pipeline().refine.model_dump() == existing.Refinement().model_dump()
    assert source.run.wcs.children == (source.prepare, existing.run)
    assert source.run.wcs.context == 'task' and existing.run.wcs.context == 'experiment'
    assert source.prepare.wcs.children == (source.prepare_task,)
    assert existing.run.wcs.top_level


def test_prepare_target_uses_metadata_and_keeps_experiment_outside_task(tmp_path):
    task = Task.initialize(tmp_path / 'workspace/tasks/Example')
    recipe = tmp_path / 'not-the-website.yaml'
    recipe.write_text('metadata: {website: actual-site}\nprojects: {ground: [fragment.yaml]}\n')
    settings = Settings(tmp_path, {})
    token = invocation_settings.set(settings)
    calls = []
    try:
        with patch.object(Task, 'prepare_experiment', lambda self, name, file, **kw: calls.append((name, file, kw))):
            source.prepare_task.fn(str(task.directory), str(recipe), None)
        name, file, kwargs = calls[0]
        assert name == 'generate' and file == recipe
        assert kwargs['destination'] == tmp_path / 'workspace/actual-site/generate_Example'
        assert not kwargs['destination'].is_relative_to(task.directory)
    finally:
        invocation_settings.reset(token)


def test_bound_environment_does_not_require_source_or_derive_new_target(tmp_path):
    from wcs_recipe.yaml_io import dump_yaml
    task = Task.initialize(tmp_path / 'task')
    (task.directory / 'task.yaml').write_text(dump_yaml({'experiments': {'generate': str(tmp_path / 'existing')}}))
    token = invocation_settings.set(Settings(tmp_path, {}))
    try:
        with patch.object(Task, 'prepare_experiment', return_value={}) as prepare:
            source.prepare_task.fn(str(task.directory), 'missing.yaml', None)
        assert prepare.call_args.kwargs['destination'] is None
    finally:
        invocation_settings.reset(token)


def test_preparation_precedes_pipeline_and_forwards_only_actual_experiment():
    calls = []
    async def invoke(child, directory, options, *, wait_for=()):
        calls.append((child, directory, options.model_dump(), wait_for))
        return {'directory': '/rendered/site'} if child is source.prepare else {'complete': True}
    with patch.object(source, 'invoke', invoke):
        result = asyncio.run(source.run.fn('/task', source.Environment(recipe='experiments/site.yaml')))
    assert [item[0] for item in calls] == [source.prepare, existing.run]
    assert calls[1][1] == '/rendered/site' and calls[1][3] == [{'directory': '/rendered/site'}]
    assert result['pipeline'] == {'complete': True}


def test_failed_preparation_does_not_enter_original_pipeline():
    calls = []
    async def invoke(child, *args, **kwargs):
        calls.append(child)
        raise RuntimeError('preparation failed')
    with patch.object(source, 'invoke', invoke), pytest.raises(RuntimeError, match='preparation failed'):
        asyncio.run(source.run.fn('/task', source.Environment(recipe='site.yaml')))
    assert calls == [source.prepare]


def test_dashboard_discovers_required_recipe_and_original_nested_parameters():
    repo = Path(__file__).resolve().parents[3]
    root = next(node for node in catalog.tasks(repo, 'task') if node['name'] == source.run.name)
    environment = next(field for field in root['fields'] if field['key'] == 'environment')
    assert environment['required']
    recipe = next(field for field in environment['fields'] if field['key'] == 'recipe')
    assert recipe['widget'] == 'recipe' and recipe['recipe_purpose'] == 'generate'
    assert recipe['experiment_role'] == 'generate' and recipe['required']
    assert root['children'][1]['entrypoint'].endswith('/workflows/pipelines/generate.py:run')
    assert root['children'][1]['after'] == [root['children'][0]['key']]
