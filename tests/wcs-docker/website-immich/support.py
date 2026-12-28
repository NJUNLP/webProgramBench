import json
import os
from pathlib import Path
from website_scene import WebsiteScene

class ImmichScene(WebsiteScene):
    def cli(self, module, args, label, expected=0):
        if label not in ('up', 'up-second'):
            return super().cli(module, args, label, expected)
        import threading, time
        observed={}
        stopped=threading.Event()
        def watch():
            while not stopped.wait(.1):
                events=self.output/(label+'.events.jsonl')
                result=self.output/(label+'.json')
                if events.exists() and not result.exists():
                    try:
                        rows=[json.loads(x) for x in events.read_text().splitlines()]
                        if any(x['type']=='wcs.command.progress' for x in rows):
                            observed.update(progress_visible_before_result_file=True,event_count=len(rows))
                            return
                    except (ValueError,OSError): pass
        thread=threading.Thread(target=watch,daemon=True);thread.start()
        try:
            result=super().cli(module,args,label,expected)
        finally:
            stopped.set();thread.join()
        assert observed, 'No live progress observed before final JSON'
        (self.output/(label+'-live-observation.json')).write_text(json.dumps(observed,indent=2)+'\n')
        return result

    def export(self):
        service='website/api'
        self.execute(service, ['sh','/opt/wcs/export.sh'], 'export-metadata')
        for name in ('audit-registry.mjs','audit.py'):
            self.exp(['copy','in',str(self.experiment),service,str(self.scene/'inputs'/name),('/usr/src/app/server/'+name if name.endswith('.mjs') else '/tmp/'+name)], 'copy-'+name)
        self.execute(service,['python3','/tmp/audit.py'],'audit-metadata')
        # Copy into a new batch; only replace the consumer pointer after validation.
        batch=self.work/'exports-batch'
        batch.mkdir()
        self.exp(['copy','out',str(self.experiment),service,'/exports/.',str(batch)],'copy-metadata')
        inputs = self.repo / 'docker/websites/immich/input'
        for name in ('initial_rsg.json','initial_variables.json','provided_resource_values.json'):
            assert (batch/name).read_bytes() == (inputs/name).read_bytes()
        assert json.loads((batch/'endpoints.json').read_text())['endpoints']
        assert json.loads((batch/'schema.json').read_text())['tables']
        pointer=self.work/'exports.next'
        pointer.symlink_to(batch.name)
        os.replace(pointer,self.work/'exports')

        import hashlib
        def hashes():
            return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.work/'exports').iterdir()}
        before=hashes()
        failed=self.work/'failed-copy'
        failed.mkdir()
        self.exp(['copy','out',str(self.experiment),service,'/nonexistent-wcs-export/.',str(failed)],'copy-failure',expected=1)
        assert hashes()==before
        retry=self.work/'exports-retry'
        retry.mkdir()
        self.exp(['copy','out',str(self.experiment),service,'/exports/.',str(retry)],'copy-retry')
        assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in retry.iterdir()}==before
        pointer.symlink_to(retry.name)
        os.replace(pointer,self.work/'exports')
        print('[通过] 容器导出及 copy out 失败均保留旧输入包，完整重试成功。',flush=True)
