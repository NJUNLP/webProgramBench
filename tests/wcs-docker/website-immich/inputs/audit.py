import fnmatch
import hashlib
import json
import subprocess
from pathlib import Path

root = Path('/exports')
raw = json.loads((root/'endpoints.raw.json').read_text())['endpoints']
routes = json.loads((root/'endpoints.json').read_text())['endpoints']
registry = json.loads(subprocess.check_output(['node', '/usr/src/app/server/audit-registry.mjs']))
def key(r): return r['path'], tuple(r['methods']), r['controller'], r['action']
assert sorted(map(key, raw)) == sorted(map(key, registry))
rules = json.loads(Path('/opt/wcs/endpoint-exclusions.json').read_text())
hits = {}
for rule in rules:
    hits[rule['path']] = sum(fnmatch.fnmatchcase(r['path'], rule['path']) for r in raw)
    assert hits[rule['path']], rule
expected = [
    r for r in raw
    if not any(
        fnmatch.fnmatchcase(r['path'], rule['path'])
        and set(r['methods']) <= set(rule.get('methods', r['methods']))
        for rule in rules
    )
]
assert routes == expected
assert any(r['path']=='/api/admin/users/:id' and r['methods']==['PATCH'] for r in routes)

def sql(query):
    return subprocess.check_output(['psql','-XAtq','-v','ON_ERROR_STOP=1','-c',query],text=True).splitlines()
schema = json.loads((root/'schema.json').read_text())['tables']
assert sorted(t['schema']+'.'+t['name'] for t in schema) == sorted(sql("select table_schema||'.'||table_name from information_schema.tables where table_type='BASE TABLE' and table_schema='public'"))
for t in schema:
    name = t['name']
    assert sorted(c['name'] for c in t['columns']) == sorted(sql("select column_name from information_schema.columns where table_schema='public' and table_name='"+name+"'"))
    assert t['primary_key'] == sql("select k.column_name from information_schema.table_constraints c join information_schema.key_column_usage k using (constraint_catalog,constraint_schema,constraint_name) where c.table_schema='public' and c.table_name='"+name+"' and c.constraint_type='PRIMARY KEY' order by k.ordinal_position")
    assert len(t['foreign_keys']) == int(sql("select count(*) from information_schema.table_constraints where table_schema='public' and table_name='"+name+"' and constraint_type='FOREIGN KEY'")[0])
    fk_rows=sql("select tc.constraint_name||'|'||k.column_name||'|'||u.table_name||'|'||u.column_name from information_schema.table_constraints tc join information_schema.key_column_usage k using (constraint_catalog,constraint_schema,constraint_name) join information_schema.referential_constraints rc using (constraint_catalog,constraint_schema,constraint_name) join information_schema.key_column_usage u on u.constraint_catalog=rc.unique_constraint_catalog and u.constraint_schema=rc.unique_constraint_schema and u.constraint_name=rc.unique_constraint_name and u.ordinal_position=k.position_in_unique_constraint where tc.table_schema='public' and tc.table_name='"+name+"' and tc.constraint_type='FOREIGN KEY' order by tc.constraint_name,k.ordinal_position")
    independent={}
    for row in fk_rows:
        constraint,column,target,target_column=row.split('|')
        group=independent.setdefault(constraint,{'columns':[],'references_table':target,'references_columns':[]})
        group['columns'].append(column);group['references_columns'].append(target_column)
    def fk_key(f): return tuple(f['columns']),f['references_table'],tuple(f['references_columns'])
    assert sorted(map(fk_key,t['foreign_keys']))==sorted(map(fk_key,independent.values()))
    assert sorted(i['name'] for i in t['indexes']) == sorted(sql("select indexname from pg_indexes where schemaname='public' and tablename='"+name+"'"))
print(json.dumps({'registry_routes':len(registry),'published_routes':len(routes),'tables':len(schema),'exclusion_hits':hits,'columns_keys_indexes_checked':True}))

def hashes():
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()}
import os
before=hashes()
previous_batch=root.resolve()
failure=subprocess.run(['sh','/opt/wcs/export.sh'],env={**os.environ,'WCS_EXPORT_FAIL_AFTER_ROUTES':'1'})
assert failure.returncode == 23
assert hashes() == before
assert root.resolve() == previous_batch
subprocess.run(['sh','/opt/wcs/export.sh'],check=True)
assert root.resolve() != previous_batch
for name in ('initial_rsg.json','initial_variables.json','provided_resource_values.json'):
    assert (root/name).read_bytes() == (Path('/opt/wcs/input')/name).read_bytes()
print(json.dumps({'failed_export_preserved_previous_batch':True,'retry_success':True,'initial_inputs_preserved':True}))
