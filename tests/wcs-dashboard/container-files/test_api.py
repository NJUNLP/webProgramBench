"""Adapter boundaries and cancellable observation, without Docker or business work."""
import asyncio
from pathlib import Path
from threading import Event, get_ident

import pytest
from fastapi.testclient import TestClient
from wcs_dashboard.app import create_app, thread_stream
from wcs_dashboard.commands import prepare
from wcs_exp import files


def test_container_routes_keep_paths_and_original_bytes(tmp_path, monkeypatch):
    calls = []
    raw = b'\xff\x00fixture'
    def read(directory, service, path, settings, **options):
        calls.append((directory, service, path, options))
        return {'path': path, 'size': len(raw), 'offset': options.get('offset', 0),
                'next_offset': len(raw), **files.payload(raw)}
    monkeypatch.setattr(files, 'read_file', read)
    def chunks(*args, **kwargs):
        threads = [get_ident()]
        yield raw[:2]
        threads.append(get_ident())
        yield raw[2:]
        assert len(set(threads)) == 1
    monkeypatch.setattr(files, 'iter_file_bytes', chunks)
    monkeypatch.setattr(files, 'list_files', lambda *args: {'path': '/run', 'entries': []})
    params = {'directory': 'experiment', 'service': 'tools/worker', 'path': '/run/中文.bin'}
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/files', params=params).json()['directory'] == '/run'
        response = client.get('/api/text', params={**params, 'offset': 1, 'size': 3})
        assert files.content_bytes(response.json()) == raw
        assert calls[-1] == (tmp_path / 'experiment', 'tools/worker', '/run/中文.bin', {'offset': 1, 'size': 3})
        assert client.get('/api/artifact', params=params).content == raw
        response = client.get('/api/download', params=params)
        assert response.content == raw and 'filename*=utf-8' in response.headers['content-disposition']
        assert all(call[-1].get('size') == 1 for call in calls[1:])


def test_observer_closes_its_generator_and_unblocks_backpressure():
    async def run():
        stop, closed = Event(), Event()
        def values():
            try:
                while not stop.is_set():
                    yield b'update'
            finally:
                closed.set()
        stream = thread_stream(values, stop)
        assert await anext(stream) == b'update'
        await stream.aclose()
        assert stop.is_set() and closed.is_set()
    asyncio.run(run())


def test_stream_propagates_reader_failure_without_replaying():
    async def run():
        calls = []
        def values():
            calls.append('read')
            yield b'first'
            raise ValueError('File unavailable')
        stream = thread_stream(values, Event())
        assert await anext(stream) == b'first'
        with pytest.raises(ValueError, match='File unavailable'):
            await anext(stream)
        assert calls == ['read']
    asyncio.run(run())


def test_cli_adapter_does_not_rebase_container_paths(tmp_path):
    command = prepare('wcs-exp', ['files', 'read', 'experiment', 'tools/worker', '/run/a file'], tmp_path)
    assert command.args.directory == tmp_path / 'experiment'
    assert command.args.container_path == '/run/a file'
