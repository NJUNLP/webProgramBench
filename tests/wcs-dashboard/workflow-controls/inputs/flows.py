"""Native Prefect parameter declarations; discovery must not execute a body."""

from typing import Annotated, Literal
from prefect import flow, task
from wcs_exp.workflow_metadata import display, parameter


@display(title="读取源码", icon="code")
@task
def inspect_source():
    raise AssertionError("UI test must never execute a task")


@display(top_level=False, title="接口分析", icon="code", children=(inspect_source,))
@flow
def endpoint(directory: str, workers: Annotated[int, parameter(label="并行数")] = 3):
    raise AssertionError("UI test must never execute a child workflow")


@display(top_level=True, title="参数与布局验证", icon="account_tree", children=(inspect_source,))
@flow
def pipeline(
    directory: str,
    model: Annotated[str, parameter(label="模型", widget="model")],
    workers: Annotated[int | None, parameter(label="并行数")] = 3,
    temperature: Annotated[float, parameter(label="温度")] = 0.7,
    action: Annotated[Literal["run", "build"], parameter(label="执行方式")] = "run",
    service: Annotated[str, parameter(label="执行服务", widget="service", advanced=True)] = "ground/ground",
    pipeline: Annotated[str, parameter(label="工作区", advanced=True)] = "AutoTestSuite",
    indices: Annotated[list[int] | None, parameter(label="目标序号", advanced=True)] = None,
    schema_file: Annotated[str | None, parameter(label="数据库描述文件", widget="file", advanced=True)] = None,
    force: Annotated[bool, parameter(label="重新执行", advanced=True)] = False,
):
    raise AssertionError("UI test must never execute a workflow")
