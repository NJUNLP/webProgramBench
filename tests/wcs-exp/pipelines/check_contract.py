"""Exercise the actual task preparation against a container filesystem stand-in."""
import json
from pathlib import Path
import shutil
from stat import S_IMODE
import subprocess
from unittest.mock import patch

SCENE=Path(__file__).resolve().parent


def exercise_contract(output,operation):
    from wcs_cli import Settings
    from wcs_cli.settings import invocation_settings
    from wcs_exp.workflow_tasks import execute,copy_in
    workspace=Path(output)/'task-contract'
    directory=workspace/'experiment'
    exported=directory/'exports';exported.mkdir(parents=True,exist_ok=True)
    (directory/'experiment.yaml').write_text('metadata:\n  website: fixture\n')
    task=workspace/'docker/websites/fixture/task'
    assets=task/'assets'
    assets.mkdir(parents=True,exist_ok=True)
    (task/'README.md').write_text('# Fixture website\n\nUse the [sample](assets/sample.txt).\n')
    (assets/'sample.txt').write_text('public fixture\n')
    (task/'README.md').chmod(0o600)
    (assets/'sample.txt').chmod(0o600)
    (assets/'example.sh').write_text('#!/bin/sh\necho public fixture\n')
    (assets/'example.sh').chmod(0o700)
    assets.chmod(0o700)
    for name in ('endpoints.json','schema.json'):
        shutil.copyfile(SCENE/'inputs/task-contract'/name,exported/name)
    originals={p.name:p.read_bytes() for p in exported.iterdir()}
    target=directory/'artifacts/inference/task-inputs';target.mkdir(parents=True,exist_ok=True)
    (target/'schema.json').write_text('retired rich export')
    (target/'unowned.json').write_text('must not be copied')
    public_files=('endpoints.json','database_schema.json','accounts.json')
    for name in public_files:
        (target/name).touch(mode=0o600)
    container=workspace/'container'
    remote=container/'workspace/task-inputs';remote.mkdir(parents=True,exist_ok=True)
    (remote/'schema.json').write_text('retired rich export')
    def command(root,service,argv):
        assert root==str(directory) and service=='sandbox/agent'
        if argv[0]=='mkdir':(container/argv[-1].lstrip('/')).mkdir(parents=True)
        elif argv[:2]==['rm','-rf']:shutil.rmtree(container/argv[-1].lstrip('/'))
        elif argv[:4]==['chmod','-R','a+rwX','--']:
            subprocess.run([*argv[:4], *(container/path.lstrip('/') for path in argv[4:])], check=True)
        elif argv[:2]==['/bin/sh','-ec']:
            assert argv[-2:]==['/workspace/task-inputs','/workspace/task']
            subprocess.run([*argv[:-4], *(container/path.lstrip('/') for path in argv[-4:])], check=True)
        else:raise AssertionError(argv)
        return {}
    def copy(root,service,source,destination):
        assert root==str(directory) and service=='sandbox/agent'
        path=container/destination.lstrip('/');path.parent.mkdir(parents=True,exist_ok=True)
        if Path(source).is_dir():
            assert Path(source).name=='task'
            shutil.copytree(source,path)
        else:
            assert Path(source).name in public_files
            shutil.copy2(source,path)
        return {}
    prepared_task=container/'workspace/task'
    token=invocation_settings.set(Settings(workspace, {}))
    try:
        with patch.object(execute,'fn',command),patch.object(copy_in,'fn',copy):
            result=operation(str(directory),'sandbox/agent')
            before={p.name:p.read_bytes() for p in remote.iterdir()}
            (prepared_task/'obsolete.txt').write_text('stale task attachment')
            operation(str(directory),'sandbox/agent')
            assert before=={p.name:p.read_bytes() for p in remote.iterdir()}
    finally:
        invocation_settings.reset(token)
    assert set(before)==set(public_files)
    for name in public_files:
        assert S_IMODE((remote/name).stat().st_mode)==0o666
        assert S_IMODE((target/name).stat().st_mode)==0o600
    endpoints=json.loads((remote/'endpoints.json').read_text())
    assert endpoints=={'endpoints':[{'method':'GET','path':'/users'},
        {'method':'POST','path':'/users'},{'method':'GET','path':'/users/:id'}]}
    schema=json.loads((remote/'database_schema.json').read_text())
    assert set(schema['tables'])=={'public.users','tenant.users','public.events'}
    for key,table in schema['tables'].items():
        assert set(table)=={'table_name','columns','primary_keys'} and table['table_name']==key
        assert all(set(column)=={'name','udt_name'} for column in table['columns'])
    assert schema['tables']['public.users']['columns']==[{'name':'id','udt_name':'int8'},{'name':'roles','udt_name':'_text'}]
    assert schema['tables']['public.events']['columns']==[{'name':'state','udt_name':'_OrderState'},{'name':'amount','udt_name':'numeric'}]
    assert {p.name:p.read_bytes() for p in exported.iterdir()}==originals
    assert (target/'unowned.json').exists() and not (target/'schema.json').exists()
    assert result['task']=='/workspace/task/README.md'
    for name, mode in (('README.md',0o666),('assets/sample.txt',0o666),('assets/example.sh',0o777)):
        assert (prepared_task/name).read_bytes()==(task/name).read_bytes()
        assert (target.parent/'task'/name).read_bytes()==(task/name).read_bytes()
        assert S_IMODE((prepared_task/name).stat().st_mode)==mode
        assert S_IMODE((target.parent/'task'/name).stat().st_mode)==S_IMODE((task/name).stat().st_mode)
    assert S_IMODE((prepared_task/'assets').stat().st_mode)==0o777
    assert not (prepared_task/'obsolete.txt').exists()
    print('[通过] 公开契约格式和网站任务附件正确。容器副本对各 UID 可读写，宿主权限保持原样。',flush=True)
    return result
