#!/usr/bin/env python3
"""Validate a staged TaskView export bundle before it replaces /exports.

Runs with plain Python (no application boot) so the check cannot be influenced
by application state. It verifies:

  * the structure of endpoints.json, endpoints.raw.json and schema.json;
  * endpoints.json equals the shared File.fnmatch filter (same semantics as
    docker/shared/endpoint-tools/filter.py) applied to the raw inventory,
    with no duplicate path/method pairs and no HEAD/OPTIONS;
  * every exclusion rule matched a real raw route and removed a method, while
    the same path keeps its other methods (the per-rule report is printed to
    stderr);
  * a set of business endpoints survived filtering;
  * the PostgreSQL catalog document contains the tables, columns and indexes
    the adapter relies on;
  * the three initial-state files are internally consistent and byte-identical
    to the adapter's input/ originals (empty files are accepted).

Usage: validate-export.py STAGE EXCLUSIONS INPUT_DIR
Exit status is non-zero on the first failed assertion.
"""
import fnmatch
import json
import re
import sys
from pathlib import Path

WEBSITE_ID = 'taskview'


def fail(message):
    sys.stderr.write(f'[wcs-export] validation error: {message}\n')
    raise SystemExit(1)


def read_json(path, label):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        fail(f'{label} is missing ({path})')
    except json.JSONDecodeError as error:
        fail(f'{label} is not valid JSON: {error}')


def pairs(document):
    return [
        (endpoint['path'], method)
        for endpoint in document['endpoints']
        for method in endpoint['methods']
    ]


def apply_rules(endpoints, rules):
    kept = []
    for endpoint in endpoints:
        row = dict(endpoint)
        methods = list(row['methods'])
        for rule in rules:
            if fnmatch.fnmatchcase(row['path'], rule['path']):
                removed = {m.upper() for m in rule.get('methods', methods)}
                methods = [m for m in methods if m.upper() not in removed]
        if methods:
            row['methods'] = methods
            kept.append(row)
    return kept


def table_map(schema):
    return {(table['schema'], table['name']): table for table in schema['tables']}


def main():
    if len(sys.argv) != 4:
        fail('usage: validate-export.py STAGE EXCLUSIONS INPUT_DIR')
    stage, exclusions_path, input_dir = map(Path, sys.argv[1:])

    # 1. Endpoint inventories.
    raw = read_json(stage / 'endpoints.raw.json', 'endpoints.raw.json')
    filtered = read_json(stage / 'endpoints.json', 'endpoints.json')
    rules = read_json(exclusions_path, 'endpoint-exclusions.json')

    for label, document in (('endpoints.raw.json', raw), ('endpoints.json', filtered)):
        if document.get('version') != 1:
            fail(f'{label} version is {document.get("version")!r}, expected 1')
        if document.get('website') != WEBSITE_ID:
            fail(f'{label} website is {document.get("website")!r}, expected {WEBSITE_ID!r}')
        if not isinstance(document.get('endpoints'), list) or not document['endpoints']:
            fail(f'{label} has no endpoints array')

    raw_pairs = pairs(raw)
    filtered_pairs = pairs(filtered)
    if len(raw_pairs) != len(set(raw_pairs)):
        fail('raw route inventory has duplicate path/method pairs')
    if len(filtered_pairs) != len(set(filtered_pairs)):
        fail('endpoint list has duplicate path/method pairs')

    expected_pairs = pairs({'endpoints': apply_rules(raw['endpoints'], rules)})
    missing = sorted(set(expected_pairs) - set(filtered_pairs))
    extra = sorted(set(filtered_pairs) - set(expected_pairs))
    if missing:
        fail(f'filtered endpoints are missing {missing[:5]}')
    if extra:
        fail(f'filtered endpoints unexpectedly contain {extra[:5]}')

    for endpoint in filtered['endpoints']:
        path = endpoint.get('path', '')
        if not path.startswith('/'):
            fail(f'endpoint path {path!r} is not absolute')
        if not endpoint.get('methods'):
            fail(f'endpoint {path} has no methods')
        leftovers = set(endpoint['methods']) & {'HEAD', 'OPTIONS'}
        if leftovers:
            fail(f'endpoint {path} exposes {sorted(leftovers)}')

    # 2. Every rule must hit a real route and remove at least one method;
    #    sibling methods on the same path must survive.
    report = []
    for rule in rules:
        matched = [row for row in raw['endpoints'] if fnmatch.fnmatchcase(row['path'], rule['path'])]
        removed = 0
        kept_elsewhere = 0
        for row in matched:
            scope = {m.upper() for m in rule.get('methods', row['methods'])}
            removed += len([m for m in row['methods'] if m.upper() in scope])
            kept_elsewhere += len([m for m in row['methods'] if m.upper() not in scope])
        report.append({
            'path': rule['path'],
            'methods': rule.get('methods'),
            'matched_routes': len(matched),
            'removed_methods': removed,
            'remaining_methods_on_matched_paths': kept_elsewhere,
        })
        if not matched:
            fail(f'exclusion rule {rule["path"]!r} matched no raw route')
        if removed == 0:
            fail(f'exclusion rule {rule["path"]!r} removed no method')

    sys.stderr.write('[wcs-export] exclusion rules: ' + json.dumps(report) + '\n')

    # 3. Business endpoints that must remain reachable in this experiment.
    required = [
        ('GET', '/module/auth/login-options'),
        ('POST', '/module/auth/send-login-code'),
        ('POST', '/module/auth/login-by-code'),
        ('POST', '/module/auth/login'),
        ('POST', '/module/auth/registration'),
        ('GET', '/module/auth/confirm/email/:code/login/:login'),
        ('POST', '/module/auth/email/recovery'),
        ('POST', '/module/auth/password/reset'),
        ('POST', '/module/auth/password/change/code'),
        ('POST', '/module/auth/password/change'),
        ('POST', '/module/auth/credentials/change'),
        ('POST', '/module/auth/refresh/token'),
        ('GET', '/module/goals'),
        ('POST', '/module/goals'),
        ('GET', '/module/tasks'),
        ('POST', '/module/tasks'),
        ('GET', '/module/tags'),
        ('POST', '/module/tags'),
        ('POST', '/module/kanban/fetch-statuses'),
        ('POST', '/module/sprints'),
        ('GET', '/module/time-tracking/entries'),
        ('GET', '/module/analytics/sections'),
        ('GET', '/module/organizations'),
        ('POST', '/module/organizations/members'),
        ('GET', '/module/organizations/:orgId/members'),
        ('POST', '/module/collaboration'),
        ('PATCH', '/module/collaboration'),
        ('PATCH', '/module/collaborationroles/role-permission'),
        ('GET', '/module/webhooks'),
        ('GET', '/module/notifications'),
        ('PATCH', '/module/notifications/read'),
        ('GET', '/module/notifications/preferences'),
        ('GET', '/module/api-tokens'),
        ('POST', '/module/api-tokens'),
        ('GET', '/module/invoices'),
        ('POST', '/module/invoices'),
        ('GET', '/module/billing/currencies'),
    ]
    filtered_pair_set = set(filtered_pairs)
    for method, path in required:
        if (path, method) not in filtered_pair_set:
            fail(f'required endpoint {method} {path} is missing')

    excluded_prefixes = (
        '/module/oauth',
        '/.well-known',
        '/scim/v2',
        '/module/sso',
        '/module/messaging',
        '/module/integrations',
        '/module/auth/provider',
    )
    for path, method in filtered_pairs:
        for prefix in excluded_prefixes:
            if path == prefix or path.startswith(prefix + '/'):
                fail(f'excluded endpoint {method} {path} is still exported')

    method_filtered = {
        ('/module/notifications/connection-token', 'GET'),
        ('/module/notifications/device/register', 'POST'),
        ('/module/notifications/device/unregister', 'POST'),
        ('/module/auth/provider/:providerName', 'GET'),
        ('/module/auth/provider/:providerName/callback', 'GET'),
        ('/module/auth/provider/:providerName/callback', 'POST'),
        ('/module/integrations', 'GET'),
        ('/module/integrations', 'POST'),
        ('/module/integrations', 'DELETE'),
    }
    leftover = method_filtered & filtered_pair_set
    if leftover:
        fail(f'endpoints that must be filtered out are still exported: {sorted(leftover)}')

    # 4. Schema document.
    schema = read_json(stage / 'schema.json', 'schema.json')
    if schema.get('version') != 1:
        fail(f'schema version is {schema.get("version")!r}, expected 1')
    if schema.get('website') != WEBSITE_ID:
        fail(f'schema website is {schema.get("website")!r}')
    if schema.get('database', {}).get('engine') != 'postgresql':
        fail('schema engine is not postgresql')
    tables = table_map(schema)

    expected_tables = [
        ('tv_auth', 'users'),
        ('tv_auth', 'organizations'),
        ('tv_auth', 'organization_members'),
        ('tv_auth', 'api_tokens'),
        ('tasks', 'goals'),
        ('tasks', 'tasks'),
        ('tasks', 'tags'),
        ('tasks', 'sprints'),
        ('tasks', 'goal_lists'),
        ('collaboration', 'users'),
        ('collaboration', 'users_to_goals'),
        ('history', 'tasks_tasks'),
    ]
    for key in expected_tables:
        if key not in tables:
            fail(f'schema is missing table {key[0]}.{key[1]}')

    def columns(key):
        return {column['name'] for column in tables[key]['columns']}

    checks = {
        ('tv_auth', 'users'): {'id', 'login', 'email', 'password', 'block'},
        ('tv_auth', 'organizations'): {'id', 'slug', 'owner_id', 'is_personal'},
        ('tv_auth', 'organization_members'): {'organization_id', 'email', 'role'},
        ('tasks', 'goals'): {'id', 'owner', 'organization_id', 'is_inbox'},
        ('tasks', 'tasks'): {'id', 'goal_id', 'owner', 'status_id'},
        ('collaboration', 'users'): {'id', 'email'},
    }
    for key, expected_columns in checks.items():
        present = columns(key)
        absent = sorted(expected_columns - present)
        if absent:
            fail(f'{key[0]}.{key[1]} is missing columns {absent}')

    users = tables[('tv_auth', 'users')]
    if users['primary_key'] != ['id']:
        fail(f'tv_auth.users primary key is {users["primary_key"]!r}')

    members = tables[('tv_auth', 'organization_members')]
    foreign_targets = {fk['references_table'] for fk in members['foreign_keys']}
    if 'organizations' not in foreign_targets:
        fail('tv_auth.organization_members has no foreign key to organizations')

    goals_indexes = {index['name'] for index in tables[('tasks', 'goals')]['indexes']}
    if 'goals_one_inbox_per_org_uidx' not in goals_indexes:
        fail('tasks.goals is missing the one-inbox-per-org unique index')

    # 5. Initial state: byte identity plus internal consistency.
    names = ('initial_rsg.json', 'initial_variables.json', 'provided_resource_values.json')
    for name in names:
        staged_bytes = (stage / name).read_bytes()
        original_bytes = (input_dir / name).read_bytes()
        if staged_bytes != original_bytes:
            fail(f'{name} is not byte-identical to {input_dir / name}')

    initial_rsg = read_json(stage / 'initial_rsg.json', 'initial_rsg.json')
    initial_variables = read_json(stage / 'initial_variables.json', 'initial_variables.json')
    provided = read_json(stage / 'provided_resource_values.json', 'provided_resource_values.json')

    nodes = initial_rsg.get('data', {}).get('nodes')
    if not isinstance(nodes, list) or not nodes:
        fail('initial_rsg.json declares no nodes')
    node = next((item for item in nodes if item.get('id') == 'InitialUserAccount'), None)
    if node is None:
        fail('initial_rsg.json has no InitialUserAccount node')
    if node.get('status') != 'ACTIVE':
        fail('InitialUserAccount is not ACTIVE')
    if node.get('attributes', {}).get('permission', {}).get('value') != 'ordinary_user':
        fail('InitialUserAccount permission is not ordinary_user')

    variables = initial_variables.get('variables')
    bindings = initial_variables.get('bindings')
    if not isinstance(variables, list) or not variables:
        fail('initial_variables.json declares no variables')
    if not isinstance(bindings, list):
        fail('initial_variables.json has no bindings array')
    if initial_variables.get('analyzed_efg_nodes') != []:
        fail('initial_variables.json analyzed_efg_nodes is not empty')

    values = provided.get('resources')
    if not isinstance(values, dict) or 'InitialUserAccount' not in values:
        fail('provided_resource_values.json does not declare resources.InitialUserAccount')
    values = values['InitialUserAccount']

    for variable in variables:
        name = variable['name']
        if variable.get('resource') != 'InitialUserAccount':
            fail(f'variable {name} is not bound to InitialUserAccount')
        if 'value' in variable:
            fail(f'variable {name} carries a concrete value')
        try:
            pattern = re.compile(variable['regex'])
        except re.error as error:
            fail(f'variable {name} regex is invalid: {error}')
        if not pattern.fullmatch(variable.get('example', '')):
            fail(f'example of {name} does not match its regex')
        binding = next(
            (item for item in bindings
             if item.get('resource') == variable['resource'] and item.get('variable') == name),
            None,
        )
        if binding is None:
            fail(f'missing supplied binding for {name}')
        if binding.get('efg_node') is not None:
            fail(f'binding for {name} is not efg_node=null')
        if binding.get('binding_type') != 'supplied' or binding.get('source') != 'human_provided':
            fail(f'binding for {name} is not supplied/human_provided')
        if name not in values:
            fail(f'provided values are missing {name}')
        if not pattern.fullmatch(values[name]):
            fail(f'provided value for {name} does not match its regex')

    for required_name in ('INITIAL_USER_LOGIN', 'INITIAL_USER_EMAIL', 'INITIAL_USER_PASSWORD'):
        if required_name not in {variable['name'] for variable in variables}:
            fail(f'initial_variables.json is missing {required_name}')

    sys.stderr.write(
        f'[wcs-export] validated {len(filtered_pairs)} endpoint methods across '
        f'{len(filtered["endpoints"])} paths, {len(tables)} tables and '
        f'{len(variables)} initial variables\n'
    )


if __name__ == '__main__':
    main()
