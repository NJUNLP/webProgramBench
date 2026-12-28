"""Server-owned operations; observers read a disk stream and never execute work."""

import json
from pathlib import Path
import shutil
from threading import Lock, Thread

from wcs_cli.events import make_event


class Operation:
    def __init__(self, command):
        self.command = command
        self.started = make_event(command.source, 'wcs.command.started', {'command': command.args.command_id})
        self.id = self.started['id']
        self.started['subject'] = 'urn:wcs:command:' + self.id
        self.lock = Lock()
        directory = getattr(command.args, 'directory', None)
        # Assembled is an input, not a rendered instance. Never create a render target early.
        rendered = directory if command.package == 'wcs-exp' or command.args.command_id == 'compose.release' else None
        base = Path(rendered) / 'logs/dashboard' if rendered and Path(rendered).is_dir() else command.settings.cwd / 'workspace/.dashboard/operations'
        self.path = base / self.id
        self.path.mkdir(parents=True)
        (self.path / 'request.json').write_text(json.dumps({
            'package': command.package, 'command': command.args.command_id,
            'directory': str(directory) if directory else None}, ensure_ascii=False))
        self.reply = None
        self.thread = Thread(target=self.work, name='wcs-' + self.id)

    def observe(self, event):
        with self.lock:
            with (self.path / 'events.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(event, ensure_ascii=False) + '\n')

    def work(self):
        self.reply = self.command.run(self.observe, self.started)
        with self.lock:
            (self.path / 'result.json').write_text(json.dumps(self.reply, ensure_ascii=False))
            created = self.command.args.command_id == 'experiment.create' and (Path(self.command.args.destination) / 'experiment.yaml').is_file()
            if created or (self.command.args.command_id == 'compose.render' and self.reply['exit_code'] == 0):
                destination = Path(self.command.args.destination) / 'logs/dashboard' / self.id
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(self.path), destination)
                self.path = destination

    def info(self):
        return {'id': self.id, 'source': self.command.source, 'events_url': f'/api/operations/{self.id}/events',
                'result_url': f'/api/operations/{self.id}', 'reply': self.reply,
                'state': 'finished' if self.reply else 'running' if self.thread.is_alive() else 'unknown'}

    def events(self, offset=0):
        with self.lock:
            path = self.path / 'events.jsonl'
            if not path.exists():
                return [], offset, True
            with path.open('rb') as stream:
                stream.seek(offset)
                rows = []
                while stream.tell() - offset < 65536 and (line := stream.readline()):
                    rows.append((json.loads(line), stream.tell()))
                return rows, stream.tell(), stream.tell() == path.stat().st_size


class Operations:
    def __init__(self, cwd):
        self.cwd, self.active = Path(cwd), {}

    def start(self, command):
        operation = Operation(command)
        self.active[operation.id] = operation
        operation.thread.start()
        return operation.info()

    def get(self, identity):
        if identity in self.active:
            return self.active[identity]
        return None

    def history(self, identity):
        # A restarted server can show retained evidence, but cannot own the old process.
        for base in (self.cwd / 'workspace/.dashboard/operations', self.cwd / 'workspace'):
            pattern = identity + '/result.json' if base.name == 'operations' else '**/logs/dashboard/' + identity + '/result.json'
            for path in base.glob(pattern):
                return {'id': identity, 'state': 'finished', 'reply': json.loads(path.read_text())}
        return {'id': identity, 'state': 'unknown', 'reply': None}

    def close(self):
        for operation in list(self.active.values()):
            operation.thread.join()
