"""Real WCS destroy with independent resident BusyBox provider/consumer fixtures."""
import json
import importlib.util
from pathlib import Path
import sys
from unittest.mock import patch

import docker
from wcs_cli import load_settings
from wcs_cli.settings import invocation_settings
from wcs_exp import operations
from wcs_recipe.yaml_io import dump_yaml
from wcs_resource_manager.observed import WORKSPACE_LABEL

SCENE=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENE.parents[2]))
spec=importlib.util.spec_from_file_location('judge_release_support',SCENE/'support.py')
support=importlib.util.module_from_spec(spec);spec.loader.exec_module(support)
initialize,prepare,command=support.initialize,support.prepare,support.command
from workflows.judge import environment


def test_completed_runtime_releases_docker_objects_but_keeps_provider_and_score(tmp_path):
    print('[真实 Docker] 独立 BusyBox 提供方/恢复消费者，验证 destroy 释放容器、卷与借贷，保留提供方和成绩。')
    print('[范围] 此子场景替代 DNS 写入；不操作正式 judge、Prefect 或模型。')
    work=tmp_path
    initialize(work)
    provider=work/'inputs/provider.compose.yaml'
    provider.write_text(dump_yaml({'services':{'resident':{'image':'busybox:1.36','command':['sleep','infinity'],
        'networks':{'hub':{'ipv4_address':'{{ auto }}'}}}},
        'networks':{'hub':{'ipam':{'config':[{'subnet':'{{ auto }}','gateway':'{{ auto }}'}]}}}}))
    settings=load_settings(work)
    owned=[]
    connection=docker.from_env()
    try:
        mail = work / 'inputs/mail.compose.yaml'
        mail.write_text(dump_yaml({
            'services': {'mail': {
                'image': 'busybox:1.36',
                'command': ['sleep', 'infinity'],
                'networks': {'mailnet': {'ipv4_address': '{{ auto }}'}},
                'volumes': ['mail-state:/mail'],
            }},
            'networks': {'mailnet': {'ipam': {'config': [{'subnet': '{{ auto }}', 'gateway': '{{ auto }}'}]}}},
            'volumes': {'mail-state': {}},
        }))
        judge = prepare(work, 'judge', {'projects': {'infra': [str(provider)], 'mail': [str(mail)]}})
        owned.append(judge)
        command(work,['up',str(judge)],'provider-up')
        assert command(work,['reset',str(judge),'mail'],'judge-mail-reset')['reset']
        fragment=work/'inputs/restore.compose.yaml'
        fragment.write_text(dump_yaml({'services':{'resident':{'image':'busybox:1.36','command':['sleep','infinity'],
            'networks':{'hub':{'ipv4_address':'{{ auto }}'},'private':{'ipv4_address':'{{ auto }}'}},'volumes':['state:/state']}},
            'networks':{'hub':{'external':True,'name':'{{ ref:judge/infra#/networks/hub/name }}'},
                'private':{'ipam':{'config':[{'subnet':'{{ auto }}','gateway':'{{ auto }}'}]}}},'volumes':{'state':{}}}))
        restored=prepare(work,'restore',{'dependencies':{'judge':str(judge)},'projects':{'sandbox':[str(fragment)]}})
        owned.append(restored)
        command(work,['up',str(restored)],'restore-up')
        selector={'label':WORKSPACE_LABEL+'='+str(restored)}
        assert connection.containers.list(all=True,filters=selector)
        assert connection.networks.list(filters=selector)
        assert connection.volumes.list(filters=selector)
        before=command(work,['status',str(judge)],'provider-before')
        root=judge/'workspace/evaluations/this-run'
        score=root/'output/score.json';score.parent.mkdir(parents=True)
        score.write_text('{"task_score":{"score":0}}')
        result={'directory':str(judge),'rendered':str(restored),'state':'completed','score':json.loads(score.read_text())}
        environment.save(root,result)
        token=invocation_settings.set(settings)
        try:
            with patch.object(environment,'bind_dns') as dns:
                cleaned=environment.cleanup_task.fn(str(judge),str(root))
                dns.assert_called_once_with(str(judge),None)
        finally:invocation_settings.reset(token)
        assert cleaned=={'cleaned':[str(restored)]}
        assert environment.context(judge,root)=={**result,'runtime_released':True}
        assert score.is_file()
        released=command(work,['status',str(restored)],'restore-released')
        assert released['reservation_state']=='released' and released['unexpected_objects']==[]
        assert all(s['container_id'] is None for p in released['projects'] for s in p['services'])
        assert not connection.containers.list(all=True,filters={'label':WORKSPACE_LABEL+'='+str(restored)})
        assert not connection.networks.list(filters={'label':WORKSPACE_LABEL+'='+str(restored)})
        assert not connection.volumes.list(filters={'label':WORKSPACE_LABEL+'='+str(restored)})
        after=command(work,['status',str(judge)],'provider-after')
        ids=lambda status:[s['container_id'] for p in status['projects'] for s in p['services']]
        assert ids(before)==ids(after) and after['consumers']==[]
        assert command(work,['destroy',str(judge)],'judge-release')['reservation_state']=='released'
        print('[通过] 零分成绩和证据保留；恢复对象和借贷已释放，提供方容器未重建。')
    finally:
        connection.close()
        for directory in reversed(owned):
            if operations.status(directory,settings)['reservation_state']!='released':
                command(work,['destroy',str(directory)],'fixture-release-'+directory.name)
