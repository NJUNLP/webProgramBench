"""Update private policy input and detect an interrupted native reload."""
import json
from pathlib import Path
import sys

if __package__:
    from .apply_security import write
else:
    from apply_security import write


def apply(source, destination=Path('/run/wcs-policy/blocked.txt'),
          descriptor=Path('/opt/wcs/descriptor.json'),
          active=Path('/run/hivekit/proxy/policies/blacklist.txt')):
    changed = write(Path(destination), Path(source).read_bytes())
    sources = json.loads(Path(descriptor).read_text())['policyFiles']
    rows = [line for filename in sources for line in Path(filename).read_text().splitlines()]
    expected = ('\n'.join(rows) + '\n').encode()
    return {'changed': changed, 'reload_required': not active.exists() or active.read_bytes() != expected}


if __name__ == '__main__':
    print(json.dumps(apply(sys.argv[1])))
