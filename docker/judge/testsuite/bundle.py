"""Index a release directory or prepare one publication inside a judge runner."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import shutil
import sys
from tempfile import TemporaryDirectory


BUNDLE_ROOT = Path('/opt/wcs/judge-bundle')


def index(root):
    rows = []
    for record in sorted(root.glob('*/*/publication.json')):
        package = record.parent
        origin = json.loads(record.read_text())
        timestamp = origin.get('published_at')
        published = (datetime.fromisoformat(timestamp) if timestamp else
                     datetime.fromtimestamp(record.stat().st_mtime, timezone.utc))
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        rows.append({'package': package.relative_to(root).as_posix(), 'identity': origin['identity'],
                     'published_at': published.astimezone(timezone.utc).isoformat()})
    if not rows:
        raise ValueError(f'No publications found under {root}/<experiment>/<version>')
    return rows


def copy_publication(root, package, identity, destination):
    relative = PurePosixPath(package)
    if len(relative.parts) != 2 or relative.is_absolute() or '..' in relative.parts:
        raise ValueError(f'Invalid bundle publication path: {package}')
    source = root / relative
    if destination.is_dir():
        check_publication(destination, identity)
        return
    if not source.is_dir():
        # Retried groups can reuse their container after the original bundle was
        # removed. The previous attempt's prepared package is still immutable.
        records = sorted(destination.parent.parent.glob('*/package/publication.json'))
        source = next((record.parent for record in records
                       if json.loads(record.read_text())['identity'] == identity), None)
    if source is None or source.resolve() != source:
        raise ValueError(f'Bundle publication does not exist: {package}')

    with TemporaryDirectory(prefix='.package-', dir=destination.parent) as temporary:
        staged = Path(temporary) / 'package'
        shutil.copytree(source, staged)
        check_publication(staged, identity)
        staged.rename(destination)


def check_publication(package, identity):
    # Use the same verifier shipped with the existing Redistributable runner.
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(package))
    try:
        from shared.lib_publication import verify_package

        if verify_package(package)['identity'] != identity:
            raise ValueError(f'Bundle publication changed: {package}')
    finally:
        sys.path.pop(0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    index_parser = commands.add_parser('index')
    index_parser.add_argument('directory', type=Path)
    prepare_parser = commands.add_parser('prepare')
    prepare_parser.add_argument('package')
    prepare_parser.add_argument('identity')
    prepare_parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    if args.command == 'index':
        print(json.dumps(index(args.directory), ensure_ascii=False, separators=(',', ':')))
    else:
        copy_publication(BUNDLE_ROOT, args.package, args.identity, args.destination)
