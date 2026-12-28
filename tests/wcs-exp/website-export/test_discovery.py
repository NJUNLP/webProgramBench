from contextlib import nullcontext
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

REPO=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(REPO))
from workflows.testsuite import export
from wcs_recipe.assembly import assemble_experiment


def workspace(models):
    class Fixture:
        def __init__(self,*args,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def operation(self,**kwargs):return nullcontext()
        def capture(self):return models
    return Fixture


def marked():return {'labels':{export.EXPORT_INPUTS_LABEL:'true'}}


def test_discovers_only_marked_service_in_any_project():
    models={'frontend':{'services':{'target':{}}},'application':{'services':{
        'runtime':marked(),'worker':{'labels':{export.EXPORT_INPUTS_LABEL:'false'}}}}}
    with patch.object(export,'Workspace',workspace(models)),patch.object(export,'current_settings',return_value=None):
        assert export.export_service('experiment')=='application/runtime'


@pytest.mark.parametrize('models,message',[
    ({'website':{'services':{'target':{}}}},'No service declares'),
    ({'one':{'services':{'api':marked()}},'two':{'services':{'target':marked()}}},'Multiple input export services')])
def test_missing_or_ambiguous_label_requires_explicit_service(models,message):
    with patch.object(export,'Workspace',workspace(models)),patch.object(export,'current_settings',return_value=None):
        with pytest.raises(ValueError,match=message):export.export_service('experiment')
        assert export.export_service('experiment','chosen/backend')=='chosen/backend'


def test_explicit_override_does_not_inspect_or_require_labels():
    with patch.object(export,'Workspace',side_effect=AssertionError('Must not inspect')):
        assert export.export_service('experiment','legacy/target')=='legacy/target'


@pytest.mark.parametrize('site',[p.parent.name for p in (REPO/'docker/websites').glob('*/compose.yaml')])
def test_builtin_adapters_declare_one_exporter_after_official_normalization(site):
    folder=REPO/f'experiments/testsuite/{site}'
    recipe=folder/'adapt.yaml'
    if not recipe.exists():recipe=folder/'generate.yaml'
    result=assemble_experiment(recipe)
    models=result.projects
    expected = 'target'
    if site in ('baserow', 'immich', 'taskview', 'crater', 'securo', 'plane'):
        expected = 'api'
    elif site == 'homeland':
        expected = 'app'
    with patch.object(export,'Workspace',workspace(models)),patch.object(export,'current_settings',return_value=None):
        assert export.export_service('experiment')=='website/'+expected
