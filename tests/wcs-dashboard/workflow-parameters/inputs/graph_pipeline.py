"""A real generated TopoGraph pipeline with deterministic, model-free agents."""
import importlib
import os
import signal
import subprocess
import json
from pathlib import Path
import re
import shutil
import sys
import threading


class Pipeline:
    def __init__(self, repo, output):
        self.root=output/'pipeline'
        if self.root.exists():shutil.rmtree(self.root)
        from AutoTestSuite.shared.lib_generate import generate
        inputs=output/'pipeline-inputs';inputs.mkdir(exist_ok=True)
        endpoints={'endpoints':[{'method':'POST','path':'/a'},{'method':'POST','path':'/b'}]}
        schema={'tables':{name:{'columns':[{'name':'id'}]} for name in ('accounts','profiles','seeded')}}
        (inputs/'endpoints.json').write_text(json.dumps(endpoints))
        (inputs/'schema.json').write_text(json.dumps(schema))
        generate(inputs/'endpoints.json',inputs/'schema.json',self.root)
        (self.root/'Frontend-test/output/mappings').mkdir(parents=True)
        annotations=self.root/'Endpoint-test/output/behavior-annotations';annotations.mkdir(parents=True)
        for key,produces,consumes,writes in [('a',['accounts'],['profiles','seeded'],'accounts'),('b',[],['accounts'],'profiles')]:
            data={'endpoint':{'method':'POST','path':'/'+key},'source_endpoint_file':'endpoint_'+key+'.json',
                  'behavior_annotations':[{'node_key':'POST /'+key+'#0','behavior_index':0,'suite_role':'core',
                  'suite_reason':'Fixture source evidence','operation_type':'CREATE',
                  'behavior_ref':{'method':'POST','description':key,'condition':'normal request','status_code':200},
                  'produces':produces,'consumes':consumes,'writes':[{'table':writes,'operation':'insert'}]}]}
            (annotations/('annotation_'+key+'.json')).write_text(json.dumps(data))
        self.calls={};self.lock=threading.Lock();self.starts={key:threading.Event() for key in ('profiles','seeded')}
        self.commands=[]

    def agent(self,*,prompt,log_dir,label,**kwargs):
        context=json.loads(prompt.rsplit('```json\n',1)[1].split('\n```',1)[0])
        target=re.search(r'Write the repair JSON to `([^`]+)`',prompt).group(1)
        key=context.get('missing_table','cycles')
        with self.lock:
            self.calls[key]=self.calls.get(key,0)+1
            attempt=self.calls[key]
            (self.root/'logs').mkdir(exist_ok=True)
            (self.root/'logs/fake-agent-calls.json').write_text(json.dumps(self.calls))
        log_dir.mkdir(parents=True,exist_ok=True)
        with (log_dir/'human.log').open('a') as stream:stream.write(f'Controlled agent: {key}, call {attempt}\n')
        (log_dir/'events.jsonl').write_text('')
        if key in self.starts and attempt==1:
            self.starts[key].set();self.starts['seeded' if key=='profiles' else 'profiles'].wait()
        if (key=='profiles' and attempt==1) or (key=='cycles' and attempt==1):
            raise RuntimeError('Controlled interrupted agent; retry only this job')
        if key=='seeded':
            patch={'missing_table':key,'table_decision':'no_provider_found','table_reason':'No provider found; task decision is complete','reannotations':[]}
        elif key=='profiles':
            candidate=context['candidate_providers'][0]
            patch={'missing_table':key,'table_decision':'provider_found','table_reason':'POST /b writes profiles','reannotations':[
                {**{field:candidate[field] for field in ('source_annotation_file','node_key','behavior_index')},
                 'produces':[*candidate['produces'],'profiles'],'consumes':candidate['consumes'],'repair_reason':'Provider verified'}]}
        else:
            # This SCC must include the edge added by missing-provider repair.
            assert any(node['path']=='/b' and 'profiles' in node['produces'] for node in context['node_annotations'])
            items=[]
            for node in context['node_annotations']:
                consumes=node['consumes']
                if attempt>=3 and node['path']=='/a':consumes=[value for value in consumes if value!='profiles']
                items.append({**{field:node[field] for field in ('source_annotation_file','node_key','behavior_index','produces')},
                              'consumes':consumes,'suite_reason':'Source-verified optional profile lookup',
                              'repair_reason':'Remove the remaining false dependency' if attempt>=3 else 'First valid patch retains a cycle'})
            patch={'cycle_scc_id':context['cycle']['scc_id'],'reannotations':items}
        Path(target).parent.mkdir(parents=True,exist_ok=True)
        Path(target).write_text(json.dumps(patch))

    def execute(self,directory,service,argv,*,events=None):
        action=next(value for value in argv if value.startswith('resolve-'))
        args=argv[argv.index(action):]
        args=args[:args.index('-o')]
        self.commands.append(action)
        number=len(self.commands)
        output=self.root/'logs/native';output.mkdir(parents=True,exist_ok=True)
        stdout=output/f'{number}.events.jsonl';human=output/f'{number}.human.log';data=output/f'{number}.json'
        environment=dict(os.environ)
        control=next(value for value in argv if value.startswith('WCS_AUTOTESTSUITE_CONTROL_DIR='))
        environment['WCS_AUTOTESTSUITE_CONTROL_DIR']=control.split('=',1)[1]
        process=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),str(self.root),*args,
            '-o','human='+str(human),'-o','json='+str(data),'-o','event='+str(stdout)],
            env=environment,start_new_session=True)
        try:result=process.wait()
        finally:
            if process.poll() is None:
                os.killpg(process.pid,signal.SIGTERM);process.wait()
        record=self.root/'logs/fake-agent-calls.json'
        self.calls=json.loads(record.read_text()) if record.exists() else {}
        print(human.read_text(),flush=True)
        assert result==0,human.read_text()
        return {'stdout':str(stdout)}


if __name__=='__main__':
    root=Path(sys.argv[1])
    sys.path.insert(0,str(root));sys.path.insert(0,str(root/'TopoGraph-test'))
    runner=Pipeline.__new__(Pipeline);runner.root=root
    record=root/'logs/fake-agent-calls.json'
    runner.calls=json.loads(record.read_text()) if record.exists() else {}
    runner.lock=threading.Lock();runner.starts={key:threading.Event() for key in ('profiles','seeded')}
    import shared.lib_static
    shared.lib_static.run_opencode=runner.agent
    import analysis
    raise SystemExit(analysis.main(sys.argv[2:]))
