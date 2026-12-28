"""Retain native OpenAPI operations; reconcile against the live framework registry.

Missing documentation is explicit. No serializers, parameters or responses are
inferred from handler names or from a neighbouring endpoint.
"""
import copy
import json
import re
import sys
from pathlib import Path

HTTP = {'get', 'put', 'post', 'delete', 'options', 'head', 'patch', 'trace'}

def canonical(path):
    return re.sub(r'\{[^/{}]+\}|:[A-Za-z_][A-Za-z_0-9]*', '{}', path)

def reconcile(native, registry, log):
    index = {}
    for row in registry['endpoints']:
        for method in row['methods']:
            key = (canonical(row['path']), method.upper())
            if key in index:
                raise ValueError(f'Ambiguous runtime route: {key}')
            index[key] = row
    matched = {}
    operations = []
    for path, item in native['paths'].items():
        for method, operation in item.items():
            if method not in HTTP:
                continue
            candidates = {canonical(path)}
            # Use the native server base path, rather than guessing an /api prefix.
            for server in item.get('servers', native.get('servers', [])):
                url = server['url']
                if url.startswith('/'):
                    candidates.add(canonical(url.rstrip('/') + '/' + path.lstrip('/')))
            keys = [(p, method.upper()) for p in candidates if (p, method.upper()) in index]
            if len(keys) != 1:
                raise ValueError(f'Native operation has {len(keys)} registry matches: {method} {path}')
            key = keys[0]
            if key in matched:
                raise ValueError(f'Multiple native operations match {key}')
            row = copy.deepcopy(index[key])
            # Keep the exact operation as well as its consumer-accessible fields.
            row.update(copy.deepcopy(operation))
            row.update(path=index[key]['path'], methods=[method.upper()],
                       native_openapi_path=path, native_operation=copy.deepcopy(operation),
                       native_path_item={k:copy.deepcopy(v) for k,v in item.items() if k not in HTTP},
                       documentation_source='native-openapi')
            matched[key] = row
            operations.append(row)
    recovered = []
    warnings = log.splitlines()
    for key, original in index.items():
        if key in matched:
            continue
        row = copy.deepcopy(original)
        identity = row.get('view_class', row.get('controller', '')).split('.')[-1]
        evidence = [line for line in warnings if identity and identity in line and re.search(r'warning|error', line, re.I)]
        if row.get('transport'):
            reason = 'separate-protocol-registry'
        elif row.get('schema_excluded'):
            reason = 'explicit-schema-exclusion'
        elif evidence:
            reason = 'native-generator-diagnostic'
        else:
            reason = 'undocumented-runtime-route'
        row.update(methods=[key[1]], documentation_source='runtime-registry',
                   recovery={'reason':reason, 'diagnostics':evidence,
                             'request_response_schema_available':False})
        operations.append(row)
        recovered.append({'path':row['path'], 'method':key[1], **row['recovery']})
    result = {**copy.deepcopy(registry),
              **{k:copy.deepcopy(v) for k,v in native.items() if k not in ('paths', 'openapi')},
              'openapi_version':native['openapi'],
              'source':'native OpenAPI plus independently enumerated runtime-only routes',
              'native_artifact':'openapi.native.json',
              'endpoints':sorted(operations, key=lambda e:(e['path'], e['methods']))}
    report = {'native_operations':len(matched), 'runtime_operations':len(index),
              'recovered_operations':recovered, 'unmatched_native_operations':[],
              'diagnostic_lines':[x for x in warnings if re.search(r'warning|error', x, re.I)]}
    return result, report

if __name__ == '__main__':
    directory = Path(sys.argv[1])
    native = json.loads((directory/'openapi.native.json').read_text())
    registry = json.loads((directory/'endpoints.registry.json').read_text())
    result, report = reconcile(native, registry, (directory/'native-generation.log').read_text())
    for name, value in [('endpoints.raw.json',result), ('native-coverage.json',report)]:
        (directory/name).write_text(json.dumps(value, indent=2)+'\n')
