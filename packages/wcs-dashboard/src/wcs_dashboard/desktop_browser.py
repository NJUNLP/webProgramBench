"""Standalone stdlib script sent through exec; no WCS installation in containers."""

import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler


PROFILE = '/tmp/chrome'
PORT = '9222'
LOG = Path('/tmp/wcs-desktop-chrome.log')


def browser_pid():
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            args = (process / 'cmdline').read_bytes().decode(errors='replace').split('\0')
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        # Match the desktop's identity, never the generic Chrome process name.
        if (f'--user-data-dir={PROFILE}' in args
            and f'--remote-debugging-port={PORT}' in args
            and not any(a.startswith(('--type=', '--headless')) for a in args)):
            return int(process.name)
    return None


def main():
    # Serialize only competing launches of this desktop, including other tabs.
    with open('/tmp/wcs-desktop-chrome.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        opener = build_opener(ProxyHandler({}))

        def pages():
            try:
                with opener.open(f'http://127.0.0.1:{PORT}/json/list') as response:
                    return [p for p in json.load(response) if p.get('type') == 'page']
            except (URLError, ConnectionError):
                return []

        pid = browser_pid()
        if pid and pages():
            print(json.dumps({'state': 'existing', 'pid': pid, 'port': int(PORT),
                'profile': PROFILE, 'display': os.environ['DISPLAY']}))
            return
        chrome = next((value for name in ('google-chrome', 'google-chrome-stable',
            'chromium', 'chromium-browser') if (value := shutil.which(name))), None)
        if chrome is None:
            raise RuntimeError('No Chrome/Chromium executable installed in this display client')
        args = [chrome, '--no-sandbox', '--disable-dev-shm-usage', '--ozone-platform=x11',
            '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
            '--use-gl=angle', '--use-angle=swiftshader', '--disable-extensions', '--disable-quic', '--disable-sync',
            '--remote-debugging-address=127.0.0.1', f'--remote-debugging-port={PORT}',
            f'--user-data-dir={PROFILE}', '--window-size=1920,1080',
            '--new-window', 'http://website.test']
        with LOG.open('a') as log:
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True, env={**os.environ, 'TMPDIR': '/tmp'})
        while True:
            pid = browser_pid()
            if pid and pages():
                print(json.dumps({'state': 'started', 'pid': pid, 'port': int(PORT),
                    'profile': PROFILE, 'display': os.environ['DISPLAY'], 'log': str(LOG)}))
                return
            if process.poll() is not None and not pid:
                raise RuntimeError(f'Chrome exited ({process.returncode}):\n{LOG.read_text(errors="replace")}')
            time.sleep(0.1)


if __name__ == '__main__':
    main()
