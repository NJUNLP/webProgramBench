"""Apply the shared inference prompt through the active Harness's native input."""

import json
import os
from pathlib import Path
from shlex import quote
import sys

if __package__:
    from .apply_security import write
else:
    from apply_security import write


def apply(harness, root, prompt):
    if harness == 'mini-swe-agent':
        from yaml import safe_dump, safe_load

        config = root / 'prompts/mini.yaml'
        settings = safe_load(config.read_text(encoding='utf-8'))
        settings['agent']['system_template'] = prompt
        write(config, safe_dump(settings, allow_unicode=True, sort_keys=False), 0o644)
    elif harness == 'opencode':
        config = root / 'opencode.base.json'
        settings = json.loads(config.read_text(encoding='utf-8'))
        agent = settings.get('default_agent') or 'build'
        options = settings.setdefault('agent', {}).setdefault(agent, {})
        options['prompt'] = prompt
        write(config, json.dumps(settings, ensure_ascii=False, indent=2) + '\n', 0o644)
    elif harness == 'pi':
        # Pi discovers project SYSTEM.md only for trusted projects. Supply the
        # native CLI option from the Harness directory, outside the workspace.
        launcher = root / 'bin/pi'
        native = launcher.with_name('pi-native')
        if not native.is_symlink():
            native.symlink_to(launcher.readlink())
        path = root / 'system-prompt.md'
        write(path, prompt, 0o644)
        write(launcher, f'#!/bin/sh\nexec {quote(str(native))} --system-prompt {quote(str(path))} "$@"\n', 0o755)
    else:
        raise ValueError(f'Unsupported inference Harness: {harness}')


if __name__ == '__main__':
    harness = os.environ.get('HIVEKIT_HARNESS', 'mini-swe-agent')
    root = Path('/opt/hivekit/harness') / harness
    prompt = Path(sys.argv[1]).read_text(encoding='utf-8')
    if harness == 'mini-swe-agent' and (root / 'executor/render-instructions.py').is_file():
        prefix = Path('/workspace/.wcs-agent.md')
        write(prefix, prompt, 0o644)
        print(prefix)
    else:
        if harness == 'mini-swe-agent':
            # Older mini images supply the YAML parser in the Harness environment.
            python = str(root / 'venv/bin/python')
            if sys.executable != python:
                os.execv(python, [python, *sys.argv])
        apply(harness, root, prompt)
