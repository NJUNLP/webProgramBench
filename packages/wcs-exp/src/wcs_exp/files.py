"""Read-only container files, shared by CLI and interactive observers."""
from contextlib import contextmanager
from datetime import datetime, timezone
import base64
import io
import posixpath
import stat
import tarfile
from threading import Event
from docker.errors import APIError, NotFound

from wcs_resource_manager.ledger import ResourceError
from wcs_resource_manager.workspace import Workspace

STAT = 'stat -L -c "%f %s %Y %d %i" -- "$1"'
LIST = r'''
find "$1/." -mindepth 1 -maxdepth 1 -exec sh -c '
for p do
    meta=$(stat -c "%f %s %Y %d %i" -- "$p") || continue
    printf "%s\000%s\000" "$p" "$meta"
    if [ -L "$p" ]; then readlink -n -- "$p"; fi
    printf "\000"
    if [ -d "$p" ]; then printf 1; else printf 0; fi
    printf "\000"
done' sh {} +
'''


def absolute(path):
    return posixpath.normpath('/' + str(path).lstrip('/'))


def payload(content):
    try:
        text = content.decode('utf-8')
        if '\0' not in text:
            return {'encoding': 'utf-8', 'content': text}
    except UnicodeDecodeError:
        pass
    return {'encoding': 'base64', 'content': base64.b64encode(content).decode('ascii')}


def content_bytes(value):
    return base64.b64decode(value['content']) if value['encoding'] == 'base64' else value['content'].encode('utf-8')


def metadata(mode, size, modified, identity, link=None):
    kind = 'directory' if stat.S_ISDIR(mode) else 'symlink' if stat.S_ISLNK(mode) else 'file'
    return {'type': kind, 'directory': kind == 'directory', 'size': size,
            'modified_at': datetime.fromtimestamp(modified, timezone.utc).isoformat(),
            'identity': identity, 'link_target': link or None}


class _Stream(io.RawIOBase):
    def __init__(self, chunks):
        self.chunks, self.pending = iter(chunks), b''

    def readable(self):
        return True

    def readinto(self, target):
        while not self.pending:
            self.pending = next(self.chunks, b'')
            if not self.pending:
                return 0
        n = min(len(target), len(self.pending))
        target[:n], self.pending = self.pending[:n], self.pending[n:]
        return n


class ContainerFiles:
    """Pin one owned container, without holding a lifecycle lock between reads."""
    def __init__(self, directory, service, settings):
        self.workspace = Workspace(directory, settings, readonly=True)
        try:
            with self.workspace.operation(shared=True, phases=('reserved', 'closing')):
                target = self.workspace.locate(service)
                self.container = self.workspace.client.containers.get(target['id'])
                self._tools = None
                self.base = {'directory': str(self.workspace.directory), 'service': service,
                             'container_id': target['id'], 'reservation_state': self.workspace.batch['phase']}
        except BaseException:
            self.workspace.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.workspace.close()

    @contextmanager
    def operation(self):
        with self.workspace.operation(shared=True, phases=('reserved', 'closing')):
            self.container.reload()
            self.base['reservation_state'] = self.workspace.batch['phase']
        # The immutable container ID pins the source. Observation must not hold
        # the experiment lock during I/O or make destroy wait for a browser.
        yield

    def execute(self, script, *args):
        result = self.container.exec_run(['sh', '-c', script, 'wcs-files', *map(str, args)], demux=True)
        out, error = result.output
        if result.exit_code:
            raise ResourceError('file_read_failed', (error or out or b'File access failed').decode('utf-8', errors='replace').strip())
        return out or b''

    def native_tools(self):
        if self.container.status != 'running':
            return False
        if self._tools is None:
            try:
                result = self.container.exec_run(['sh', '-c', 'command -v stat >/dev/null && command -v find >/dev/null && command -v dd >/dev/null && command -v readlink >/dev/null'])
                self._tools = result.exit_code == 0
            except APIError:
                self._tools = False
        return self._tools

    def stat(self, path):
        mode, size, modified, device, inode = self.execute(STAT, path).split()
        return metadata(int(mode, 16), int(size), int(modified), f'{self.container.id}:{device.decode()}:{inode.decode()}')

    @contextmanager
    def archive(self, path):
        chunks, _ = self.container.get_archive(path)
        try:
            with io.BufferedReader(_Stream(chunks)) as stream, tarfile.open(fileobj=stream, mode='r|*') as archive:
                yield archive
        finally:
            if hasattr(chunks, 'close'):
                chunks.close()

    @contextmanager
    def archive_target(self, path, visited=None):
        visited = set() if visited is None else visited
        if path in visited:
            raise ResourceError('symlink_loop', f'Symbolic link loop: {path}')
        visited.add(path)
        with self.archive(path) as archive:
            member = next(iter(archive))
            if member.issym():
                target = absolute(posixpath.join(posixpath.dirname(path), member.linkname))
                with self.archive_target(target, visited) as value:
                    yield value
            else:
                yield archive, member

    def list(self, path='/'):
        path = absolute(path)
        with self.operation():
            entries = []
            if self.native_tools():
                rows = self.execute(LIST, path).split(b'\0')
                for i in range(0, len(rows) - 1, 4):
                    name = rows[i].decode('utf-8', errors='replace')
                    mode, size, modified, device, inode = rows[i + 1].split()
                    item = metadata(int(mode, 16), int(size), int(modified), f'{device.decode()}:{inode.decode()}', rows[i + 2].decode('utf-8', errors='replace'))
                    item['directory'] = rows[i + 3] == b'1'
                    entries.append({'name': posixpath.basename(name), 'path': absolute(name), **item})
            else:
                with self.archive_target(path) as (archive, first):
                    if not first.isdir():
                        raise ResourceError('not_directory', f'Not a directory: {path}')
                    for member in archive:
                        relative = posixpath.relpath(member.name, first.name)
                        if relative == '.' or '/' in relative:
                            continue
                        mode = (stat.S_IFDIR if member.isdir() else stat.S_IFLNK if member.issym() else stat.S_IFREG) | member.mode
                        item = {'name': relative, 'path': absolute(posixpath.join(path, relative)),
                            **metadata(mode, member.size, member.mtime, member.name, member.linkname)}
                        if member.issym():
                            try:
                                with self.archive_target(item['path']) as (_, target):
                                    item['directory'] = target.isdir()
                            except (NotFound, ResourceError):
                                pass
                        entries.append(item)
            entries.sort(key=lambda item: (not item['directory'], item['name']))
            return {**self.base, 'path': path, 'entries': entries}

    def read(self, path, offset=0, size=None, *, previous=None):
        if offset < 0 or (size is not None and size < 0):
            raise ValueError('offset and size must be nonnegative byte counts')
        path = absolute(path)
        with self.operation():
            reset = False
            if self.native_tools():
                info = self.stat(path)
                reset = previous is not None and (info['identity'] != previous['identity'] or info['size'] < min(offset, previous['size']))
                if reset:
                    offset = 0
                if info['directory']:
                    raise ResourceError('not_file', f'Not a file: {path}')
                block, remainder = divmod(offset, 65536)
                count = '' if size is None else f'count={(remainder + size + 65535) // 65536}'
                raw = self.execute('exec dd if="$1" bs=65536 skip="$2" '+count, path, block) if size != 0 else b''
                raw = raw[remainder:None if size is None else remainder + size]
            else:
                resolved, visited = path, set()
                while True:
                    if resolved in visited:
                        raise ResourceError('symlink_loop', f'Symbolic link loop: {path}')
                    visited.add(resolved)
                    with self.archive(resolved) as archive:
                        member = next(iter(archive))
                        if member.issym():
                            resolved = absolute(posixpath.join(posixpath.dirname(resolved), member.linkname))
                            continue
                        if not member.isfile():
                            raise ResourceError('not_file', f'Not a file: {path}')
                        info = metadata(stat.S_IFREG | member.mode, member.size, member.mtime, f'{self.container.id}:{member.name}:{member.mtime}')
                        reset = previous is not None and (info['identity'] != previous['identity'] or info['size'] < min(offset, previous['size']))
                        if reset:
                            offset = 0
                        stream = archive.extractfile(member)
                        remaining = offset
                        while remaining:
                            data = stream.read(min(remaining, 65536))
                            if not data:
                                break
                            remaining -= len(data)
                        raw = stream.read() if size is None else stream.read(size)
                        break
            return {**self.base, **info, 'path': path, 'offset': offset, 'next_offset': offset + len(raw),
                    'eof': offset + len(raw) >= info['size'], 'reset': reset, **payload(raw)}


def list_files(directory, service, path, settings):
    with ContainerFiles(directory, service, settings) as files:
        return files.list(path)


def read_file(directory, service, path, settings, *, offset=0, size=None):
    with ContainerFiles(directory, service, settings) as files:
        return files.read(path, offset, size)


def follow_file(directory, service, path, settings, *, offset=0, size=None, stop=None):
    stop = stop if stop is not None else Event()
    previous = None
    with ContainerFiles(directory, service, settings) as files:
        while not stop.is_set():
            value = files.read(path, offset, size if size is not None else 65536, previous=previous)
            if previous is None or value['reset'] or value['next_offset'] != value['offset']:
                yield value
            offset, previous = value['next_offset'], value
            if value['eof'] or value['next_offset'] == value['offset']:
                stop.wait(0.25)


def iter_file_bytes(directory, service, path, settings, *, stop=None):
    with ContainerFiles(directory, service, settings) as files:
        offset, end = 0, None
        while stop is None or not stop.is_set():
            value = files.read(path, offset, min(1048576, end - offset) if end is not None else 1048576)
            if end is None:
                end = max(value['size'], value['next_offset'])
            raw = content_bytes(value)
            if raw:
                yield raw
            offset = value['next_offset']
            if offset >= end or not raw:
                return
