"""Apply adapter exclusions to a native framework route inventory."""
import fnmatch
import json
import sys
from pathlib import Path

document = json.load(sys.stdin)
rules = json.loads(Path(sys.argv[1]).read_text())
kept = []
for endpoint in document['endpoints']:
    row = dict(endpoint)
    methods = list(row['methods'])
    for rule in rules:
        if fnmatch.fnmatchcase(row['path'], rule['path']):
            removed = {m.upper() for m in rule.get('methods', methods)}
            methods = [m for m in methods if m.upper() not in removed]
    if methods:
        row['methods'] = methods
        kept.append(row)
document['endpoints'] = kept
json.dump(document, sys.stdout, indent=2, ensure_ascii=False)
print()
