import json
import sys
from pathlib import Path

stage = Path(sys.argv[1])

document = json.loads((stage / 'endpoints.json').read_text())
raw = json.loads((stage / 'endpoints.raw.json').read_text())
assert document['endpoints'], 'endpoints.json must not be empty'
assert len(document['endpoints']) <= len(raw['endpoints'])
for row in document['endpoints']:
    assert row['methods'] and row['path'].startswith('/'), row

schema = json.loads((stage / 'schema.json').read_text())
assert schema['tables'], 'schema.json must contain tables'
assert schema['database']['engine'] == 'postgresql'
for table in schema['tables']:
    assert table['name'] and table['columns'], table

for name in ('initial_rsg.json', 'initial_variables.json', 'provided_resource_values.json'):
    assert (stage / name).read_bytes() == (Path('/opt/wcs/input') / name).read_bytes(), name
