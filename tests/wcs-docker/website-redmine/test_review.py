"""Focused browser and file/mail isolation review on the retained two instances.

Use the acceptance lock; no rebuild/reset or shared-service changes. This is
additive evidence, not a claim that the previous full-scene run used this code.
"""
import json
from pathlib import Path
import sys
import time

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
import importlib.util

_support_spec = importlib.util.spec_from_file_location('redmine_scene_support', SCENE / 'support.py')
_support = importlib.util.module_from_spec(_support_spec)
sys.modules[_support_spec.name] = _support
_support_spec.loader.exec_module(_support)
WORK, EXPERIMENT, exp = _support.WORK, _support.EXPERIMENT, _support.exp


def main():
    output = SCENE / 'output/supervisor-review'
    output.mkdir(parents=True, exist_ok=True)
    second = WORK / 'second'

    def execute(directory, service, command, label):
        data = exp(['exec', str(directory), service, '--', *command], 'review-' + label)
        text = Path(data['stdout']).read_text()
        stderr = Path(data['stderr']).read_text()
        (output / (label + '.stdout')).write_text(text)
        (output / (label + '.stderr')).write_text(stderr)
        print(text, flush=True)
        return text

    for directory, label in [(EXPERIMENT, 'first'), (second, 'second')]:
        for source in ['check.py', 'mail-review.py']:
            exp(['copy', 'in', str(directory), 'ground/ground', str(SCENE / 'inputs' / source), '/workspace/' + source],
                'review-copy-' + label + '-' + source)
    exp(['copy', 'in', str(EXPERIMENT), 'ground/ground', str(SCENE / 'inputs/browser-review.py'), '/workspace/browser-review.py'],
        'review-copy-browser')
    execute(EXPERIMENT, 'ground/ground', ['python3', '/workspace/browser-review.py'], 'browser')
    exp(['copy', 'out', str(EXPERIMENT), 'ground/ground', '/workspace/browser-review/.', str(output / 'browser')], 'review-browser-evidence')
    browser = json.loads((output / 'browser/verification.json').read_text())
    assert browser['passed']

    # Same pathname in independently named application file volumes. The full
    # scene separately covered native HTTP attachment upload/download/persistence.
    marker = '/usr/src/redmine/files/wcs-supervisor-isolation-' + str(time.time_ns()) + '.txt'
    execute(EXPERIMENT, 'website/target', ['sh', '-c', 'printf first > ' + marker], 'file-first-write')
    execute(second, 'website/target', ['sh', '-c', 'test ! -e ' + marker], 'file-second-absent')
    execute(second, 'website/target', ['sh', '-c', 'printf second > ' + marker], 'file-second-write')
    assert execute(EXPERIMENT, 'website/target', ['cat', marker], 'file-first-read') == 'first'
    assert execute(second, 'website/target', ['cat', marker], 'file-second-read') == 'second'

    def mail(directory, mode, label):
        text = execute(directory, 'ground/ground', ['python3', '/workspace/mail-review.py', mode], label)
        return json.loads(text.strip().splitlines()[-1])
    first_before = mail(EXPERIMENT, 'snapshot', 'mail-first-before')
    second_before = mail(second, 'snapshot', 'mail-second-before')
    first_new = mail(EXPERIMENT, 'trigger', 'mail-first-trigger')
    second_after_first = mail(second, 'snapshot', 'mail-second-after-first')
    assert first_before != first_new['snapshot']
    assert second_before == second_after_first
    second_new = mail(second, 'trigger', 'mail-second-trigger')
    first_after_second = mail(EXPERIMENT, 'snapshot', 'mail-first-after-second')
    assert second_before != second_new['snapshot']
    assert first_new['snapshot'] == first_after_second
    assert first_new['recipient'] == second_new['recipient']
    result = {'passed': True, 'browser': browser, 'files_isolated_same_path': True,
              'mail_isolated_same_recipient': True, 'first_mail_before': first_before,
              'second_mail_before': second_before, 'first_new_mail': first_new,
              'second_new_mail': second_new, 'second_unchanged_after_first': second_after_first,
              'first_unchanged_after_second': first_after_second}
    (output / 'verification.json').write_text(json.dumps(result, indent=2) + '\n')
    print('[PASS] Authenticated browser, retained native operation, truthful 403 exclusions, same-path file and same-recipient email isolation.', flush=True)


if __name__ == '__main__':
    main()
