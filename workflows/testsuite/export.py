"""Export the website adapter's standard input bundle into its experiment."""

from pathlib import Path
import json
import sys
from typing import Annotated

root = str(Path(__file__).resolve().parents[2])
if root not in sys.path:
    sys.path.insert(0, root)

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from wcs_cli import current_settings
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.workflow_tasks import execute, copy_out
from wcs_resource_manager.workspace import Workspace

EXPORT_INPUTS_LABEL = "io.webclonesuite.export-inputs"

WebsiteService = Annotated[str | None, parameter(
    widget="service", label_key="fields.website_service", advanced=True,
)]


def export_service(directory: str, service: str | None = None) -> str:
    if service is not None:
        return service
    with Workspace(directory, current_settings(), readonly=True) as workspace:
        with workspace.operation(shared=True):
            models = workspace.capture()
    candidates = [f"{group}/{name}" for group, model in models.items()
                  for name, definition in model.get("services", {}).items()
                  if definition.get("labels", {}).get(EXPORT_INPUTS_LABEL) == "true"]
    if not candidates:
        raise ValueError(f"No service declares {EXPORT_INPUTS_LABEL}=true; "
                         "add the label in the website Compose fragment or specify service")
    if len(candidates) > 1:
        raise ValueError("Multiple input export services: " + ", ".join(candidates)
                         + "; specify service")
    return candidates[0]


@display(title_key="stages.export_website_json", icon="data_object")
@task(name="export-website-json", retries=0, cache_policy=NO_CACHE, persist_result=False)
def export_json(directory: str, service: str):
    return execute.fn(directory, service, ["sh", "/opt/wcs/export.sh"])


@display(title_key="stages.collect_website_inputs", icon="file_download", after=(export_json,))
@task(name="collect-website-inputs", retries=0, cache_policy=NO_CACHE, persist_result=False)
def collect_inputs(directory: str, service: str):
    result = copy_out.fn(directory, service, "/exports/.", "exports")
    for name in ('endpoints.json', 'schema.json'):
        path = Path(result['destination']) / name
        document = json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return result


@display(
    top_level=False, title_key="catalog.export_inputs.title",
    description_key="catalog.export_inputs.description", icon="file_download",
    children=(export_json, collect_inputs), sequential=True,
)
@flow(name="testsuite-export-inputs", retries=0, persist_result=False)
def run(directory: str, service: WebsiteService = None):
    service = export_service(directory, service)
    exported = export_json(directory, service)
    collected = collect_inputs(directory, service, wait_for=[exported])
    destination = Path(collected["destination"])
    return {"export": exported, "copy": collected,
            "endpoints_file": str(destination / "endpoints.json"),
            "schema_file": str(destination / "schema.json")}
