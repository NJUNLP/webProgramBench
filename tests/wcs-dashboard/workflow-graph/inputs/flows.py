from prefect import flow, task
from typing import Annotated
from wcs_exp.workflow_metadata import display, parameter

@display(title_key='stages.endpoint')
@task(name='endpoint-multi')
def endpoint_multi(): pass

@display(title_key='stages.frontend')
@task(name='frontend-multi')
def frontend_multi(): pass

@display(title_key='stages.topograph')
@task(name='topograph-multi')
def topograph_multi(): pass

@display(title='扫描接口与页面', icon='code', children=(endpoint_multi, frontend_multi))
@flow(name='scan')
def scan(directory: str, workers: Annotated[int, parameter(label_key='fields.workers')] = 3):
    raise AssertionError('This UI-only scene must never execute the subflow')

@display(title='构建依赖图', icon='account_tree', children=(topograph_multi,), after=(scan,))
@flow(name='finalize')
def finalize(directory: str, workers: Annotated[int, parameter(label_key='fields.workers')] = 4):
    raise AssertionError('This UI-only scene must never execute the subflow')

@display(top_level=True, title='并行分析', description='接口与前端分析，然后构建依赖图',
         icon='account_tree', children=(scan, finalize))
@flow(name='analysis')
def analyze(directory: str,
            scan_workers: Annotated[int, parameter(node=scan,label_key='fields.workers')] = 3,
            graph_workers: Annotated[int, parameter(node=finalize,label_key='fields.workers')] = 4):
    raise AssertionError('This UI-only scene must never execute the flow')


@display(title='独立测试组', children=(scan, finalize), sequential=True, retryable=True)
@flow(name='branch')
def branch(directory: str):
    raise AssertionError('This UI-only scene must never execute the flow')


@display(top_level=True, title='动态并行', children=(scan, branch, finalize),
         sequential=True, parallel=(branch,))
@flow(name='parallel')
def parallel(directory: str):
    raise AssertionError('This UI-only scene must never execute the flow')
