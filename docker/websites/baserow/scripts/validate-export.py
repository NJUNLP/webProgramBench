import json
import sys
from pathlib import Path
p = Path(sys.argv[1])
routes = json.loads((p / 'endpoints.json').read_text())
assert routes['endpoints']
for row in routes['endpoints']:
    assert row['methods'] and row['path'].startswith('/')
(p / 'endpoints.json').write_text(json.dumps(routes, indent=2) + '\n')
schema = json.loads((p / 'schema.json').read_text())
assert schema['tables']
for name in ('initial_rsg.json', 'initial_variables.json', 'provided_resource_values.json'):
    assert (p / name).read_bytes() == (Path('/opt/wcs/input') / name).read_bytes()
