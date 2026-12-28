"""Deterministic UI observations; never contacts experimental services."""
import json

DIRECTORY='/fixtures/hours/generate'


def model_choices():
    return [{'value': f'model-{p}-{m}', 'label': f'model-{p}-{m}', 'provider': f'provider-{p}',
        'temperature': 1, 'thinking': 'enabled'} for p in range(4) for m in range(20)]


def catalog():
    recipes=[{'recipe':f'site-{n}/experiment.yaml','website':f'site-{n}','purpose':'generate','title':['Hours','Fugu'][n] if n<2 else f'Site {n:02}',
        'description':'A built-in website environment','models':['model-0-0','model-0-1'],'variables':{},
        'projects':['website','mail','ground','analysis','display']}
        for n in range(50)]
    recipes += [{**recipes[0], 'recipe':f'site-0/{purpose}.yaml','purpose':purpose}
        for purpose in ('adapt','infer','judge')]
    recipes += [{**recipes[0], 'recipe':f'site-0/definitions/generate_prior-{n:02}.yaml',
        'note':f'previous-{n:02}'} for n in range(48)]
    # A website with only saved configurations remains discoverable, folded by default.
    recipes[49]['recipe']='site-49/definitions/generate_prior.yaml'
    return {'recipes':recipes,'models':model_choices(),'tasks':[]}


def batches():
    return [{'directory':DIRECTORY if n==0 else f'/fixtures/site-{n}/generate',
        'title':'Hours' if n%2==0 else 'Fugu','purpose':'generate' if n%3 else 'adapt',
        'note':f'revision-{n:02}', 'reservation_state':'reserved','exists':True,'expected_containers':2,'projects':[],
        'completion_services':[{'project':'fixture-website','service':'migration'}]}
        for n in range(80)]


def presentation():
    return {'directory':DIRECTORY,'website':'site-0','recipe':'site-0/experiment.yaml','title':'Hours','purpose':'generate','note':'layout-review',
        'model_refs':['model-0-0','model-0-1'],'variables':{'custom':'preserved'},'models':model_choices()[:2]}


def status():
    result = {'reservation_state':'reserved','projects':[{'group':group,'services':[
        {'service':name,'container_id':f'fixture-{group}-{name}','state':'running','health':'healthy'}
        for name in names]} for group,names in [
            ('ground',['ground']),('infra',['coredns']),('website',['website','db']),
            ('mail',['front','smtp','imap','admin',*[f'mail-worker-{n}' for n in range(14)]]),
            ('analysis',['serena']),('display',['vnc'])]]}
    result['projects'][2]['services'].append({'service':'migration','container_id':'fixture-migration',
        'state':'exited','health':'not_configured','exit_code':0,'completed':True})
    return result


def actual():
    return {'containers':[item for b in batches() for item in [
        {'workspace':b['directory'],'service':'ground','oneoff':False,'active':True,
         'state':'running','health':'healthy','ports':[]},
        {'workspace':b['directory'],'project':'fixture-website','service':'migration',
         'oneoff':False,'active':False,'state':'exited','exit_code':0,'health':'not_configured','ports':[]}]]}


def entries(directory=DIRECTORY):
    return [{'path':directory+'/'+name,'name':name,'directory':False} for name in [
        'config.json','report.html',*[f'result-{n:03}.txt' for n in range(160)]]]


def text(path):
    if path.endswith('report.html'):content='<h1>Fixture report</h1><p>Preview without leaving the experiment.</p>'
    elif path.endswith('config.json'):content=json.dumps({'models':list(range(200))},indent=2)
    else:content='\n'.join(f'Line {n}: inspect the generated artifact.' for n in range(200))
    size=len(content.encode())
    return {'content':content,'offset':0,'next_offset':size,'size':size}
