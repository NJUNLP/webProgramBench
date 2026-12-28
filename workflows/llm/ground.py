"""Configure Ground OpenCode providers; business stages retain model selection."""

import json
from pathlib import Path
from typing import Annotated
import tempfile
from uuid import uuid4

from prefect import flow, task, get_run_logger
from prefect.cache_policies import NO_CACHE
from wcs_cli import current_settings
from wcs_exp.workflow_tasks import execute, copy_in
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.models import catalog
from wcs_resource_manager.workspace import Workspace

from . import openrouter


@display(title_key="catalog.configure_ground.title", icon="settings")
@task(name="configure-ground-opencode-providers", retries=0, cache_policy=NO_CACHE, persist_result=False)
def configure_providers(directory: str, service: str):
    settings = current_settings()
    logger = get_run_logger()
    with Workspace(directory, settings, readonly=True) as workspace:
        with workspace.operation(shared=True):
            experiment = workspace.read_experiment()
            workspace.locate(service, running=True)
    providers = openrouter.declarations(experiment, settings)
    logger.info("Fetching OpenRouter model metadata for %s providers", len(providers))
    native = openrouter.compile_providers(providers, openrouter.fetch_catalog(settings), settings)
    # Credentials are resolved inside this task, never as Prefect parameters or
    # task results. All preparation completes before the first container write.
    keys = {name: settings.require(provider["api_key_env"]) for name, provider in providers.items()}
    logger.info("Applying provider configuration to %s", service)
    root = Path(directory).resolve() / "logs" / "workflow-tmp"
    root.mkdir(parents=True, exist_ok=True)
    remote = "/tmp/wcs-opencode-stage-" + uuid4().hex
    with tempfile.TemporaryDirectory(prefix="providers-", dir=root) as staging:
        payload = Path(staging) / "providers.json"
        payload.write_text(json.dumps({"providers": native, "keys": keys,
                                       "managed_models": list(catalog(settings))}))
        # docker cp creates root-owned files in the container. Both staging
        # directories are private (0700); readable files inside let an arbitrary
        # service UID consume the payload without a privileged chown operation.
        payload.chmod(0o644)
        execute(directory, service, ["mkdir", "-m", "700", remote])
        try:
            copy_in(directory, service, str(Path(__file__).with_name("apply_opencode.py")), remote + "/apply.py")
            copy_in(directory, service, str(payload), remote + "/providers.json")
            result = execute(directory, service, ["python3", remote + "/apply.py", remote + "/providers.json"])
            summary = json.loads(Path(result["stdout"]).read_text())
        finally:
            execute(directory, service, ["rm", "-rf", remote])
    logger.info("Configured %s providers in %s", len(native), service)
    return {"service": service, **summary}


@display(
    top_level=False,
    title_key="catalog.configure_ground.title",
    description_key="catalog.configure_ground.description",
    icon="settings",
    children=(configure_providers,),
)
@flow(name="configure-ground-models", retries=0, persist_result=False)
def configure(
    directory: str,
    service: Annotated[
        str,
        parameter(widget="service", label_key="fields.service", advanced=True, suggest="ground/ground"),
    ] = "ground/ground",
):
    return configure_providers(directory, service)
