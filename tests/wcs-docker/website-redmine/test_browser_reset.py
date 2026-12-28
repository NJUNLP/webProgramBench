"""Focused emailed reset submission in Chrome on the retained first instance.

Run under output/site.lock. No build, lifecycle operation, or second-instance
mutation. The known synthetic admin password is changed and recorded for review.
"""
import json
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
import importlib.util

_support_spec = importlib.util.spec_from_file_location('redmine_scene_support', SCENE / 'support.py')
_support = importlib.util.module_from_spec(_support_spec)
sys.modules[_support_spec.name] = _support
_support_spec.loader.exec_module(_support)
EXPERIMENT, OUTPUT, exp = _support.EXPERIMENT, _support.OUTPUT, _support.exp


def main():
    output = SCENE / 'output/supervisor-browser-reset'
    output.mkdir(parents=True, exist_ok=True)
    print('[TEST] New reset mail -> actual HTTP link -> Chrome native form fill/click -> old password rejected -> new password accepted in Chrome.', flush=True)
    for name in ('check.py', 'browser_reset.py'):
        exp(['copy', 'in', str(EXPERIMENT), 'ground/ground', str(SCENE / 'inputs' / name),
             '/workspace/' + name], 'browser-reset-copy-' + name)
    try:
        data = exp(['exec', str(EXPERIMENT), 'ground/ground', '--',
                    'python3', '/workspace/check.py', 'browser-reset'], 'browser-reset-run')
        print(Path(data['stdout']).read_text(), flush=True)
    finally:
        command_path = OUTPUT / 'browser-reset-run.json'
        if command_path.exists():
            command = json.loads(command_path.read_text())
            for stream in ('stdout', 'stderr'):
                source = (command.get('data') or {}).get(stream)
                if source:
                    text = Path(source).read_text()
                    (output / (stream + '.log')).write_text(text)
                    if stream == 'stderr' and text:
                        print(text, file=sys.stderr, flush=True)
        exp(['copy', 'out', str(EXPERIMENT), 'ground/ground',
             '/workspace/results/password-reset-browser/.', str(output / 'browser')], 'browser-reset-copy-evidence')
    exp(['copy', 'out', str(EXPERIMENT), 'ground/ground',
         '/workspace/results/browser-reset-review.json', str(output / 'verification.json')], 'browser-reset-copy-result')
    result = json.loads((output / 'verification.json').read_text())
    assert result['passed'] and result['browser']['passed']
    assert result['browser']['old_password_rejected_in_browser']
    assert result['browser']['new_password_accepted_in_browser']
    assert not result['browser']['http_reset_submission_used']
    mail = json.loads((output / 'browser/received-mail.json').read_text())
    assert mail['new_message']['uid'] not in mail['before_uids']
    assert mail['actual_http_link'] == result['browser']['emailed_http_url']
    events = json.loads((output / 'browser/network.json').read_text())
    assert any(row.get('method') == 'GET' and row['url'] == mail['actual_http_link'] for row in events)
    assert result['browser']['native_reset_form_post_count'] == 1
    for name in ('received-reset-form', 'reset-complete-login', 'old-password-rejected', 'new-password-accepted'):
        assert (output / 'browser' / (name + '.html')).stat().st_size > 0
        assert (output / 'browser' / (name + '.png')).read_bytes().startswith(b'\x89PNG')
    print('[PASS] Same-browser reset and old/new login behavior, new Mailu UID/body/link, DOM/screenshots/network verified. Password changed only in retained first instance; see verification.json.', flush=True)


if __name__ == '__main__':
    main()
