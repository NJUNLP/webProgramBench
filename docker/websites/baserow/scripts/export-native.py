"""Use Baserow's own drf-spectacular CLI, retaining diagnostics and validation."""
import json
import subprocess
import sys
from pathlib import Path

stage = Path(sys.argv[1])
with (stage/'native-generation.log').open('w') as log:
    subprocess.run([sys.executable, '/baserow/backend/src/baserow/manage.py',
                    'spectacular', '--format', 'openapi-json', '--file',
                    str(stage/'openapi.native.json'), '--no-color'],
                   stdout=log, stderr=subprocess.STDOUT, check=True)
# Keep the original document even when upstream emits an invalid schema.
# Validation is independent of route coverage and is never reported as passed
# just because generation returned success.
from drf_spectacular.validation import validate_schema
try:
    validate_schema(json.loads((stage/'openapi.native.json').read_text()))
except Exception as exc:
    result = {'valid':False, 'validator':'drf_spectacular.validation.validate_schema',
              'error_type':type(exc).__name__, 'error':str(exc)}
else:
    result = {'valid':True, 'validator':'drf_spectacular.validation.validate_schema'}
(stage/'native-validation.json').write_text(json.dumps(result, indent=2)+'\n')
