"""Validate one staged WCS input package before it is published.

The checks are deliberately about the package's internal consistency, not
about route counts: every kept route must exist in the native Express router
audit, every exclusion rule must have removed something from the raw NestJS
inventory, and the three initial documents must still be byte-identical to the
adapter input (zero bytes included).
"""
import fnmatch
import json
import sys
from pathlib import Path

STAGE = Path(sys.argv[1])
INPUT = Path('/opt/wcs/input')
INITIAL_FILES = (
    'initial_rsg.json',
    'initial_variables.json',
    'provided_resource_values.json',
)


def fail(message):
    raise SystemExit(f'validate-export: {message}')


def load_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        fail(f'{path} is not valid JSON: {error}')


def endpoint_key(endpoint):
    return (endpoint['path'], tuple(sorted(method.upper() for method in endpoint['methods'])))


raw = load_json(STAGE / 'endpoints.raw.json')
filtered = load_json(STAGE / 'endpoints.json')
native = load_json(STAGE / 'routes.native.json')
schema = load_json(STAGE / 'schema.json')
rules = load_json(Path('/opt/wcs/endpoint-exclusions.json'))
if not isinstance(rules, list):
    fail('endpoint-exclusions.json must be a JSON array')

for document, label in ((raw, 'endpoints.raw.json'), (filtered, 'endpoints.json')):
    if document.get('website') != 'ghostfolio':
        fail(f'{label} has website={document.get("website")!r}')
    endpoints = document.get('endpoints')
    if not isinstance(endpoints, list) or not endpoints:
        fail(f'{label} has no endpoints')
    seen = set()
    for endpoint in endpoints:
        path = endpoint.get('path')
        methods = endpoint.get('methods')
        if not isinstance(path, str) or not path.startswith('/'):
            fail(f'{label} has an invalid path: {path!r}')
        if path != '/' and path.endswith('/'):
            fail(f'{label} has a trailing slash: {path!r}')
        if '//' in path:
            fail(f'{label} has an empty path segment: {path!r}')
        if not isinstance(methods, list) or not methods:
            fail(f'{label} has a route without methods: {path!r}')
        for method in methods:
            if not isinstance(method, str) or method != method.upper():
                fail(f'{label} has a non-uppercase method: {path!r} {method!r}')
        key = endpoint_key(endpoint)
        if key in seen:
            fail(f'{label} has a duplicate route: {key!r}')
        seen.add(key)

native_routes = native.get('routes')
if not isinstance(native_routes, list) or not native_routes:
    fail('routes.native.json has no routes')
native_index = {}
for route in native_routes:
    native_index.setdefault(route['path'], set()).update(
        method.upper() for method in route['methods']
    )

# The metadata inventory and the Express router must agree on every controller
# route. The router also carries ServeStatic render routes, so only the raw
# inventory is checked as a subset.
for endpoint in raw['endpoints']:
    for method in endpoint['methods']:
        if method not in native_index.get(endpoint['path'], set()):
            fail(
                'NestJS metadata and the Express router disagree: '
                f'{method} {endpoint["path"]} is missing from routes.native.json'
            )

# Re-apply the exclusions exactly like filter.py and require an exact match.
expected = []
for endpoint in raw['endpoints']:
    row = dict(endpoint)
    methods = list(row['methods'])
    for rule in rules:
        if fnmatch.fnmatchcase(row['path'], rule['path']):
            removed = {method.upper() for method in rule.get('methods', methods)}
            methods = [method for method in methods if method.upper() not in removed]
    if methods:
        row['methods'] = methods
        expected.append(row)
if [endpoint_key(row) for row in expected] != [endpoint_key(row) for row in filtered['endpoints']]:
    fail('endpoints.json does not match the exclusions applied to endpoints.raw.json')

# Each rule must actually match a raw route; a rule that removes methods must
# also remove at least one of them.
for rule in rules:
    matching = [
        endpoint
        for endpoint in raw['endpoints']
        if fnmatch.fnmatchcase(endpoint['path'], rule['path'])
    ]
    if not matching:
        fail(f'exclusion rule matched nothing: {rule["path"]}')
    if 'methods' in rule:
        requested = {method.upper() for method in rule['methods']}
        removed = [
            method
            for endpoint in matching
            for method in endpoint['methods']
            if method.upper() in requested
        ]
        if not removed:
            fail(f'exclusion rule removed no methods: {rule["path"]} {rule["methods"]}')

tables = schema.get('tables')
if schema.get('website') != 'ghostfolio':
    fail(f'schema.json has website={schema.get("website")!r}')
if not isinstance(tables, list) or not tables:
    fail('schema.json has no tables')
for table in tables:
    if not table.get('name'):
        fail('schema.json has a table without a name')
    if not table.get('columns'):
        fail(f'schema.json table {table.get("name")!r} has no columns')

for name in INITIAL_FILES:
    staged = (STAGE / name).read_bytes()
    original = (INPUT / name).read_bytes()
    if staged != original:
        fail(f'{name} differs from the adapter input')

print(
    'validate-export: '
    f'{len(raw["endpoints"])} raw routes, '
    f'{len(filtered["endpoints"])} kept routes, '
    f'{len(rules)} exclusion rules, '
    f'{len(tables)} tables',
    file=sys.stderr
)
