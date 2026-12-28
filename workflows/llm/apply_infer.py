"""Install a private model profile for the image's next session."""

import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


def apply(model, path=Path('/run/secrets/hivekit/model.json'), mode=0o400):
    path = Path(path)
    content = (json.dumps(model, sort_keys=True, indent=2) + '\n').encode()
    if path.exists() and path.read_bytes() == content:
        return {'changed': False, 'config': str(path)}
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        os.chmod(temporary, mode)
        stream.write(content)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return {'changed': True, 'config': str(path)}


def profile_for_harness(profile, harness):
    if profile['api'] != 'anthropic' or harness not in ('mini-swe-agent', 'pi'):
        return profile
    url = urlsplit(profile['baseUrl'])
    path = url.path.rstrip('/')
    # LiteLLM and Pi's Anthropic client append /v1/messages themselves.
    root = url._replace(path=path.removesuffix('/v1')).geturl()
    return {**profile, 'baseUrl': root}


def disable_read_image():
    executor = Path('/opt/hivekit/harness/mini-swe-agent/executor')
    for path in (Path('/usr/local/bin/read_image'), executor / 'read_image', executor / 'read-image.py'):
        path.unlink(missing_ok=True)

    renderer = executor / 'render-instructions.py'
    if not renderer.is_file():
        return None
    instructions = runpy.run_path(str(renderer))
    discover = instructions['discover']
    modules = set(discover(instructions['BUILTIN']))
    external = os.environ.get('HIVEKIT_HARNESS_INSTRUCTIONS_DIR')
    if external:
        modules.update(discover(Path(external)))
    enabled = os.environ.get('HIVEKIT_HARNESS_INSTRUCTIONS_ENABLED')
    if enabled is not None:
        modules.intersection_update(item.strip() for item in enabled.split(','))
    modules.discard('read-image')
    return ','.join(sorted(modules))


def enable_neon_usage(profile):
    # Temporary HiveKit integration.8 workaround. Remove when the renderer
    # forwards chat stream_options to LiteLLM instead of extra_body.
    if (os.environ.get('HIVEKIT_HARNESS', 'mini-swe-agent') != 'mini-swe-agent'
            or profile.get('api') != 'chat-completion'
            or profile.get('model') != 'gemini-4-neon/vertex_S/sfe'
            or profile.get('hparams', {}).get('stream_options', {}).get('include_usage') is not True):
        return
    path = Path('/opt/hivekit/harness/mini-swe-agent/executor/render-model.py')
    source = path.read_bytes()
    old = b"for key in ('temperature', 'max_tokens'):"
    new = b"for key in ('temperature', 'max_tokens', 'stream_options'):"
    if new in source:
        return
    if hashlib.sha256(source).hexdigest() != 'f679a4ca5501cd27180c8467e533e8f20c96e433ab962ffca937d26c4ec3dde8':
        print('Skipping Neon usage workaround: unknown HiveKit renderer', file=sys.stderr)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(source.replace(old, new, 1))
        os.fchmod(tmp.fileno(), 0o644)
    os.replace(tmp.name, path)


def install(payload):
    runtime = Path('/opt/hivekit/runtime/agent')
    socket = Path('/run/hivekit-agent-private/config.sock')
    if (runtime / 'config_store.py').is_file():
        sys.path.insert(0, str(runtime))
        from config_store import request

        model = profile_for_harness(payload['profile'], os.environ.get('HIVEKIT_HARNESS', 'mini-swe-agent'))
        enable_neon_usage(model)
        existing = request(socket, {'action': 'get'}).get('value')
        changed = existing != model
        if changed:
            request(socket, {'action': 'put', 'value': model})
        return {'changed': changed, 'config': 'daemon-memory', 'native_model': model['model']}
    if subprocess.run(['hivekit-agent', 'config', '--help'], capture_output=True).returncode == 0:
        model = profile_for_harness(payload['profile'], os.environ.get('HIVEKIT_HARNESS', 'mini-swe-agent'))
        # Stage the native override atomically. API keys and header values
        # must stay out of command arguments and the committed filesystem.
        result = apply(model, Path('/run/hivekit-agent-private/model-override.json'), mode=0o600)
    else:
        model = payload['legacy']
        result = apply(model)
    return {**result, 'native_model': model['model']}


if __name__ == '__main__':
    try:
        payload = json.loads(Path(sys.argv[1]).read_text())
        result = install(payload)
        if payload.get('disable_read_image'):
            enabled = disable_read_image()
            if enabled is not None:
                result['harness_instructions_enabled'] = enabled
        print(json.dumps(result))
    except Exception as error:
        print(f'Inference model configuration failed ({type(error).__name__})', file=sys.stderr)
        raise SystemExit(1)
