"""Reset the reusable judge's mutable business session, retaining infrastructure."""
from pathlib import Path
import sys
_repo = str(Path(__file__).resolve().parents[2])
if _repo not in sys.path:
    sys.path.insert(0, _repo)

from prefect import flow,task
from prefect.cache_policies import NO_CACHE
from wcs_cli import current_settings
from wcs_exp import operations
from wcs_exp.workflow_metadata import display
from .environment import cleanup_task

@display(title_key='stages.judge_reset_mail',icon='restart_alt',after=(cleanup_task,))
@task(name='reset-judge-mail',retries=0,cache_policy=NO_CACHE,persist_result=False)
def mail_task(directory):return operations.reset_project(directory,'mail',current_settings())

@display(top_level=False,title_key='catalog.judge_prepare.title',description_key='catalog.judge_prepare.description',
    icon='restart_alt',children=(cleanup_task,mail_task),sequential=True)
@flow(name='prepare-judge-session',retries=0,persist_result=False)
def prepare(directory:str):
    cleaned=cleanup_task(directory)
    return mail_task(directory,wait_for=[cleaned])
