"""Replace only the metadata transport, retaining the production inference flow."""

from pathlib import Path
from unittest.mock import patch

from prefect import flow
from prefect.flows import load_flow_from_entrypoint


REPO = Path(__file__).resolve().parents[4]


@flow(persist_result=False)
def model(directory: str):
    configure = load_flow_from_entrypoint(str(REPO / 'workflows/llm/infer.py') + ':configure')
    metadata = configure.fn.__globals__['openrouter']
    url = (Path(directory) / 'logs/catalog-url.txt').read_text().strip()
    with patch.object(metadata, 'MODELS_URL', url):
        return configure(directory=directory)


@flow(persist_result=False)
def security_files(directory: str):
    """Simulate an interrupted configuration before the runtime reload Task."""
    configure = load_flow_from_entrypoint(str(REPO / 'workflows/infer/security.py') + ':configure')
    return configure.fn.__globals__['configure_files'](directory, 'sandbox')


@flow(persist_result=False)
def collect_fixture(directory: str):
    """A controlled native result exercises real commit/export/destroy, no model."""
    import json
    from wcs_exp.workflow_tasks import execute
    collect = load_flow_from_entrypoint(str(REPO / 'workflows/infer/execution.py') + ':collect')

    execute(directory, 'sandbox/agent', ['sh', '-ec',
        'mkdir -p /results; printf trajectory-fixture > /results/fixture.txt; printf workspace-fixture > /workspace/fixture.txt'])
    collect.fn.__globals__['save'](directory, {'service': 'sandbox/agent', 'state': 'executed', 'exit_code': 0})
    return collect(directory)
