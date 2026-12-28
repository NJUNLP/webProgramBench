from typing import Annotated
from pydantic import BaseModel
from prefect import flow, task
from wcs_exp.workflow_metadata import display, parameter


@display(title="读取源码", icon="code", loop_until_key="workflows.missingComplete")
@task
def source():
    raise AssertionError("UI-only task must never execute")


@display(title="分析接口", icon="code", after=(source,))
@task
def analyze():
    raise AssertionError("UI-only task must never execute")


class EndpointOptions(BaseModel):
    model: Annotated[str | None, parameter(label="模型", widget="model")] = None
    service: Annotated[str, parameter(label="服务", widget="service", advanced=True)] = "ground/ground"
    workers: Annotated[int, parameter(label="并行数")] = 3
    indices: Annotated[list[int] | None, parameter(label="目标编号", advanced=True)] = None
    temperature: Annotated[float, parameter(label="温度", advanced=True)] = 0.7
    force: Annotated[bool, parameter(label="重新生成")] = False


class FrontendOptions(EndpointOptions):
    workers: Annotated[int, parameter(label="并行数")] = 4


class GraphOptions(EndpointOptions):
    workers: Annotated[int, parameter(label="并行数")] = 2


@display(title="接口分析", icon="code", children=(source, analyze))
@flow
def endpoint(directory: str, options: EndpointOptions = EndpointOptions()):
    raise AssertionError("UI-only subflow must never execute")


@display(title="前端分析", icon="web", children=(analyze,))
@flow
def frontend(directory: str, options: FrontendOptions = FrontendOptions()):
    raise AssertionError("UI-only subflow must never execute")


@display(title="构建依赖图", icon="account_tree", children=(analyze,), after=(endpoint, frontend))
@flow
def graph(directory: str, options: GraphOptions = GraphOptions()):
    raise AssertionError("UI-only subflow must never execute")


@display(top_level=True, title="完整分析", icon="account_tree", children=(endpoint, frontend, graph))
@flow
def run(
    directory: str,
    endpoint: Annotated[EndpointOptions, parameter(node=endpoint)] = EndpointOptions(),
    frontend: Annotated[FrontendOptions, parameter(node=frontend)] = FrontendOptions(),
    graph: Annotated[GraphOptions, parameter(node=graph)] = GraphOptions(),
):
    raise AssertionError("UI-only workflow must never execute")
