"""Fill the sandbox's native transparent policy from allocated Compose values."""

import importlib.util
import subprocess
import json
import os
from pathlib import Path
import sys


def descriptor(environment):
    value = json.loads(Path(__file__).with_name('descriptor.json').read_text())
    value['transparentPolicy'] = {
        # Loopback (including Docker DNS 127.0.0.11) is already allowed by the
        # native rules. Also allow its actual CoreDNS upstream on TCP/UDP 53.
        'dnsAddress': environment['WCS_HIVEKIT_DNS_IPV4'],
        'interceptPorts': [80, 443],
        'allowedDestinations': [
            {'ipv4': environment['WCS_HIVEKIT_POSTGRES_IPV4'], 'port': 5432},
            {'ipv4': environment['WCS_HIVEKIT_MAIL_IPV4'], 'port': 25},
            {'ipv4': environment['WCS_HIVEKIT_DISPLAY_IPV4'], 'port': 6000},
        ],
    }
    if environment.get('WCS_HIVEKIT_POSTGRES_HUB_IPV4'):
        value['transparentPolicy']['allowedDestinations'].append({
            'ipv4': environment['WCS_HIVEKIT_POSTGRES_HUB_IPV4'], 'port': 5432})
    return value


if __name__ == '__main__':
    Path('/run/wcs-policy').mkdir(exist_ok=True)
    Path('/run/wcs-policy/blocked.txt').touch(exist_ok=True)
    os.environ['HIVEKIT_PROXY_DESCRIPTOR_JSON'] = json.dumps(descriptor(os.environ))
    # Preserve the image's own firewall, CA staging, identity drop and plugins.
    spec = importlib.util.spec_from_file_location('native_proxy', '/opt/hivekit/runtime/proxy/entrypoint.py')
    native = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(native)
    prepare = native.secure_runtime
    def prepare_with_ingress(value):
        # The native descriptor rejects intercepting its own listen port. On
        # outbound connections REDIRECT can reuse it, leaving loopback alone.
        subprocess.run(['nft', 'add', 'rule', 'inet', 'hivekit_proxy', 'output',
            'meta', 'skuid', '!=', str(native.PROXY_UID), 'oifname', '!=', '"lo"',
            'ip', 'protocol', 'tcp', 'tcp', 'dport', '{', '8080,', '8081', '}',
            'redirect', 'to', f':{value["listenPort"]}'], check=True)
        # The application needs an HTTP listener on the judge network.
        subprocess.run(['nft', 'insert', 'rule', 'inet', 'hivekit_proxy',
            'input', 'tcp', 'dport', '18000', 'accept'], check=True)
        subprocess.run(['nft', 'insert', 'rule', 'inet', 'hivekit_proxy',
            'filter_output', 'ct', 'state', 'established,related', 'accept'], check=True)
        prepare(value)
        # Persisted workflow input stays root-private; only its staged copy is
        # readable by the native, unprivileged mitmproxy worker.
        source = Path('/run/secrets/hivekit-proxy/upstream.json')
        active = Path('/run/hivekit/proxy/wcs-upstream.json')
        active.write_bytes(source.read_bytes() if source.exists() else b'{"url":"","bypass":[]}')
        active.chmod(0o400)
        os.chown(active, native.PROXY_UID, native.PROXY_GID)
    native.secure_runtime = prepare_with_ingress
    native.main()
