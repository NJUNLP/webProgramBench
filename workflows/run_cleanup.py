"""Clean the execution evidence for explicitly selected Prefect attempts."""

from contextlib import suppress
import json
import shutil

from prefect.client.schemas.filters import FlowRunFilter
from prefect.exceptions import ObjectNotFound
from wcs_exp import workflow
from wcs_exp.prefect_config import client


def remove_records(directory, attempts, settings, *, run_ids=(), slots=()):
    ids = {str(run.id) for run in attempts} | set(map(str, run_ids))
    if not ids:
        return
    for path in (directory / 'logs/exec').glob('*/attempt.json'):
        with suppress(FileNotFoundError):
            record = json.loads(path.read_text())
            if record.get('workflow', {}).get('flow_run_id') in ids:
                shutil.rmtree(path.parent)
    for identity in ids:
        with suppress(FileNotFoundError):
            shutil.rmtree(directory / 'logs/workflows' / identity)
    with client(settings) as connection:
        for attempt in attempts:
            flows, _ = workflow._tree(connection, attempt)
            artifacts = workflow._pages(connection.read_artifacts,
                flow_run_filter=FlowRunFilter(id={'any_': list(flows)}))
            # Fetch all pages before changing the collection's offsets.
            for artifact in list(artifacts):
                with suppress(ObjectNotFound):
                    connection.delete_artifact(artifact.id)
            for flow_id in reversed(flows):
                with suppress(ObjectNotFound):
                    connection.delete_flow_run(flow_id)
        for slot in ({workflow.parallel_slot(run) for run in attempts} - {None}) | set(slots):
            with suppress(ObjectNotFound):
                connection.delete_task_run(slot)
