import json
from wcs_exp import files
from wcs_exp.cli import main


def test_follow_human_keeps_unicode_split_between_events(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    def chunks(*args, **kwargs):
        offset = 0
        for raw in (b'\xe4\xb8', b'\xad\n'):
            yield {'directory': str(tmp_path), 'service': 'tools/worker', 'path': '/text.log',
                   'size': 4, 'offset': offset, 'next_offset': offset + len(raw), 'reset': False,
                   **files.payload(raw)}
            offset += len(raw)
    monkeypatch.setattr(files, 'follow_file', chunks)
    result, events = tmp_path / 'result.json', tmp_path / 'events.jsonl'
    assert main(['files', 'read', 'experiment', 'tools/worker', '/text.log', '--follow',
        '-o', 'human', '-o', 'json=' + str(result), '-o', 'event=' + str(events)]) == 0
    assert '中' in capsys.readouterr().out
    final = json.loads(result.read_text())
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert final['data']['bytes_read'] == 4
    assert rows[-1]['data']['result'] == final
    assert b''.join(files.content_bytes(row['data']) for row in rows if row['type'] == 'wcs.command.progress') == '中\n'.encode()
