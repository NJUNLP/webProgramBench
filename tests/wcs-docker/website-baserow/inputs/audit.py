import fnmatch
import hashlib
import json
import subprocess
from pathlib import Path

root = Path('/exports')
raw = json.loads((root/'endpoints.raw.json').read_text())['endpoints']
routes = json.loads((root/'endpoints.json').read_text())['endpoints']
registry = json.loads(subprocess.check_output(['python', '/tmp/audit-registry.py']))
def key(r): return r['path'], tuple(r['methods']), r['view_class']
assert sorted(map(key, raw)) == sorted(map(key, registry))
rules = json.loads(Path('/opt/wcs/endpoint-exclusions.json').read_text())
def excluded(r, method, rule):
    return fnmatch.fnmatchcase(r['path'],rule['path']) and method in rule.get('methods',r['methods'])
hits = {}
for rule in rules:
    hits[rule['path']] = sum(excluded(r,m,rule) for r in raw for m in r['methods'])
    assert hits[rule['path']], rule
expected=[]
for r in raw:
    remaining=[m for m in r['methods'] if not any(excluded(r,m,rule) for rule in rules)]
    if remaining:expected.append({**r,'methods':remaining})
assert routes == expected
for path in ('/assistant/chat/{chat_uuid}/messages/','/assistant/chat/{chat_uuid}/cancel/'):
    assert any(r['path']==path and r['methods']==['GET'] for r in routes)
    assert any(r['path']==path and r['methods']==['DELETE'] for r in routes)
assert any(r['path']=='/mcp/{key}/sse' for r in routes)
assert any(r['path']=='/mcp/messages/' and r['methods']==['POST'] for r in routes)

def sql(query):
    return subprocess.check_output(['psql','-XAtq','-v','ON_ERROR_STOP=1','-c',query],text=True).splitlines()
schema = json.loads((root/'schema.json').read_text())['tables']
assert sorted(t['schema']+'.'+t['name'] for t in schema) == sorted(sql("select table_schema||'.'||table_name from information_schema.tables where table_type='BASE TABLE' and table_schema='public'"))
# Batch the independent information_schema queries: native templates create many
# dynamic tables, so spawning a psql process for each column/key table is wasteful.
def records(query):
    return [json.loads(line) for line in sql('select row_to_json(q) from ('+query+') q')]
columns={}
for r in records("select table_name,column_name from information_schema.columns where table_schema='public'"):
    columns.setdefault(r['table_name'],[]).append(r['column_name'])
pks={}
for r in records("select c.table_name,k.column_name from information_schema.table_constraints c join information_schema.key_column_usage k using (constraint_catalog,constraint_schema,constraint_name) where c.table_schema='public' and c.constraint_type='PRIMARY KEY' order by c.table_name,k.ordinal_position"):
    pks.setdefault(r['table_name'],[]).append(r['column_name'])
fks={}
for r in records("select tc.table_name,tc.constraint_name,k.column_name,u.table_name as target,u.column_name as target_column from information_schema.table_constraints tc join information_schema.key_column_usage k using (constraint_catalog,constraint_schema,constraint_name) join information_schema.referential_constraints rc using (constraint_catalog,constraint_schema,constraint_name) join information_schema.key_column_usage u on u.constraint_catalog=rc.unique_constraint_catalog and u.constraint_schema=rc.unique_constraint_schema and u.constraint_name=rc.unique_constraint_name and u.ordinal_position=k.position_in_unique_constraint where tc.table_schema='public' and tc.constraint_type='FOREIGN KEY' order by tc.table_name,tc.constraint_name,k.ordinal_position"):
    group=fks.setdefault(r['table_name'],{}).setdefault(r['constraint_name'],{'columns':[],'references_table':r['target'],'references_columns':[]})
    group['columns'].append(r['column_name']);group['references_columns'].append(r['target_column'])
indexes={}
for r in records("select tablename,indexname from pg_indexes where schemaname='public'"):
    indexes.setdefault(r['tablename'],[]).append(r['indexname'])
def fk_key(f):return tuple(f['columns']),f['references_table'],tuple(f['references_columns'])
for t in schema:
    name=t['name']
    assert sorted(c['name'] for c in t['columns'])==sorted(columns[name]),name
    assert t['primary_key']==pks.get(name,[]),name
    assert sorted(map(fk_key,t['foreign_keys']))==sorted(map(fk_key,fks.get(name,{}).values())),name
    assert sorted(i['name'] for i in t['indexes'])==sorted(indexes.get(name,[])),name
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
