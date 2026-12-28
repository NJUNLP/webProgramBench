"""Configure the judge runner's native OpenCode providers."""
from typing import Annotated
from prefect import flow
from wcs_exp.workflow_metadata import display,parameter
from .ground import configure_providers

@display(top_level=False,title_key='catalog.configure_judge.title',description_key='catalog.configure_judge.description',
    icon='settings',children=(configure_providers,))
@flow(name='configure-judge-models',retries=0,persist_result=False)
def configure(directory:str,service:Annotated[str,parameter(widget='service',label_key='fields.service',advanced=True,suggest='runner/runner')]='runner/runner'):
    return configure_providers(directory,service)
