from prefect import flow
from typing import Annotated
from wcs_exp.workflow_metadata import display, parameter


@display(top_level=True, title_key='catalog.endpoint.title', description_key='catalog.endpoint.description', icon='code')
@flow
def endpoint(directory: str,
             model: Annotated[str, parameter(label_key='fields.model', widget='model')],
             workers: Annotated[int, parameter(label_key='fields.workers')] = 3,
             force: Annotated[bool, parameter(label_key='fields.force', advanced=True)] = False):
    """Schema fixture only. The localization test never executes a flow."""


@display(top_level=True, title='自定义分析 · Custom', description='用户文案保持原样')
@flow
def custom(directory: str, model: str, workers: int = 3):
    """User-supplied workflow text remains unchanged."""
