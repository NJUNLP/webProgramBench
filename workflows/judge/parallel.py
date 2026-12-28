"""Build each isolated judge, run the shared evaluation, and aggregate group results."""

from pathlib import Path
from typing import Annotated

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.artifacts import create_link_artifact, create_table_artifact
from wcs_cli import current_settings
from wcs_exp import operations
from wcs_exp.models import references
from wcs_exp.workflow_metadata import display, parameter
from wcs_recipe.assembly import load_experiment
from wcs_recipe.yaml_io import dump_yaml

from AutoTestSuiteV2.shared.lib_evaluation import aggregate_node_entries
from AutoTestSuiteV2.shared.lib_io import load_json
from workflows.judge import environment, group_management


BASE_PROJECTS = {
    'infra': ['docker/shared/coredns/compose.yaml', 'experiments/judge/shared/infra.compose.yaml'],
    'mail': ['docker/shared/mailu/compose.yaml', 'experiments/testsuite/shared/mailu-hub.compose.yaml'],
    'runner': ['docker/judge/testsuite/compose.yaml', 'experiments/judge/shared/runner.compose.yaml'],
    'display': ['docker/shared/vnc/compose.yaml', 'experiments/testsuite/shared/vnc-hub.compose.yaml'],
}
Internal = Annotated[dict, parameter(internal=True)]
InternalText = Annotated[str, parameter(internal=True)]


def judge_recipe(cwd, website, definition, *, golden):
    current = cwd / 'experiments/judge' / website / 'judge.yaml'
    if current.is_file():
        base = load_experiment(current)
        base['projects'] = {key: [str(current.parent / p) for p in paths]
                            for key, paths in base['projects'].items()}
    else:
        base = {'projects': {key: [str(cwd / path) for path in paths] for key, paths in BASE_PROJECTS.items()},
                'models': references(definition), 'metadata': {'website': website,
                    'title': definition['metadata'].get('title', website), 'purpose': 'judge'}}
    if golden:
        source = cwd / 'experiments/testsuite' / website / 'generate.yaml'
        reference = load_experiment(source)
        base['projects']['infra'].append(str(cwd / 'experiments/judge/shared/golden-infra.compose.yaml'))
        base['projects']['website'] = [str(source.parent / path) for path in reference['projects']['website']]
    return base


def group_role(run_id, role):
    return f'{run_id}/{role}'


@display(title_key='multi_judge.prepare', icon='science')
@task(name='prepare-isolated-judge-experiment', retries=0, cache_policy=NO_CACHE, persist_result=False)
def prepare_task(directory, plan, role):
    from wcs_task import Task

    cwd = current_settings().cwd
    context = Task.open(directory)
    website = plan['website']
    root = Path(plan['file']).parent
    name = f"judge_{context.directory.name}_{plan['run_id']}_{role}"
    source = root / 'experiment.yaml'
    target = cwd / 'workspace' / website / name
    association = group_role(plan['run_id'], role)
    if context.describe()['experiments'].get(association) == str(target.resolve()):
        # Scoring commits result.json before Prefect can schedule release. Legacy
        # retries may have scored multiple times. Keep the first completed run.
        records = [load_json(path) for path in (target / 'workspace/evaluations').glob('*/result.json')]
        completed = min((row for row in records if row.get('state') == 'completed'),
                        key=lambda row: row.get('created_at', row['run_directory']), default=None)
        if completed is not None:
            # An interrupted attempt may still own a restore attached to this judge.
            for row in records:
                if row.get('rendered') and row.get('target') != 'golden' and not row.get('runtime_released'):
                    environment.cleanup_task.fn(str(target), row['run_directory'])
            return {'directory': str(target), 'release_directory': completed['run_directory']}
    return context.prepare_experiment(association, source, destination=target, start=plan['target'] != 'golden')


@display(title_key='multi_judge.prepare', icon='science', children=(prepare_task,))
@flow(name='prepare-multi-judge-experiment', retries=0, persist_result=False)
def prepare(directory: str, plan: Internal, role: InternalText):
    return prepare_task(directory, plan, role)


@display(title_key='multi_judge.release', icon='delete_sweep')
@task(name='release-isolated-judge-experiment', retries=0, cache_policy=NO_CACHE, persist_result=False)
def release_task(directory, run_directory):
    root = Path(run_directory)
    result = environment.context(directory, root)
    result.setdefault('judge_released', False)
    environment.save(root, result)
    operations.destroy(directory, current_settings())
    result['judge_released'] = True
    if result.get('target') == 'golden':
        result['runtime_released'] = True
    environment.save(root, result)
    summary = {'directory': directory, 'result': str(root / 'result.json'),
               'publication': result['publication'], 'judge_released': True}
    if result.get('reason'):
        summary['reason'] = result['reason']
    return summary


@display(title_key='multi_judge.release', icon='delete_sweep', children=(release_task,))
@flow(name='release-multi-judge-experiment', retries=0, persist_result=False)
def release(directory: str, run_directory: InternalText):
    return release_task(directory, run_directory)


def totals(outcomes):
    entries = []
    for row in outcomes:
        score = load_json(Path(row['result']))['score']
        entries.extend(node for node in score['per_node'].values() if node.get('included'))
    return aggregate_node_entries(entries)


def write_report(plan, outcomes):
    complete = all(row['state'] == 'completed' and row.get('result') for row in outcomes)
    result = {'run_id': plan['run_id'], 'website': plan['website'], 'runner': plan.get('runner'),
              'target': plan['target'], 'image': plan.get('image'), 'groups': outcomes,
              'state': 'completed' if complete else 'failed',
              'score': totals(outcomes) if complete and outcomes else None, 'score_scope': 'all_nodes'}
    root = Path(plan['file']).parent
    environment.save(root, result)
    return {'file': str(root / 'result.json'), **result}


@display(title_key='multi_judge.report', icon='summarize')
@task(name='summarize-multi-judge-results', retries=0, cache_policy=NO_CACHE, persist_result=False)
def report_task(plan, outcomes):
    root = Path(plan['file']).parent
    with group_management.locked(root):
        removed = group_management.removals(root)
        outcomes = [row for row in outcomes if row['role'] not in removed]
        result = write_report(plan, outcomes)
    create_link_artifact(link=(root / 'result.json').as_uri(), description='Parallel evaluation results')
    if result['score'] is not None:
        create_table_artifact(table=[{'scope': result['score_scope'], **result['score']['task_score']}],
                              description='All eligible EFG executions across groups, including setup nodes')
    return result


@display(title_key='multi_judge.report', icon='summarize', children=(report_task,))
@flow(name='summarize-multi-judge', retries=0, persist_result=False)
def report(directory: str, plan: Internal, outcomes: Annotated[list[dict], parameter(internal=True)]):
    return report_task(plan, outcomes)
