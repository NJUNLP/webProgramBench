"""Container-side updates; native image files and entrypoints remain unchanged."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def write(path, content, mode=0o400):
    path = Path(path)
    content = content.encode() if isinstance(content, str) else content
    if path.exists() and path.read_bytes() == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        os.chmod(temporary, mode)
        stream.write(content)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def proxy(root=Path('/run/secrets/hivekit-proxy'), seed=Path('/opt/wcs/defaults/proxy-ca.crt'),
          active=Path('/run/hivekit/proxy/ca-cert.pem')):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    certificate = root / 'ca-cert'
    if certificate.read_bytes() != seed.read_bytes():
        return {'changed': False, 'reload_required': not active.exists() or active.read_bytes() != certificate.read_bytes()}
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'WCS inference proxy CA')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
            key_encipherment=False, data_encipherment=False, key_agreement=False,
            key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
        .sign(key, hashes.SHA256()))
    write(root / 'ca-key', key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    write(certificate, cert.public_bytes(serialization.Encoding.PEM), 0o644)
    return {'changed': True, 'reload_required': True}


def agent(password, certificate, root=Path('/run/secrets/hivekit'),
          trust=Path('/usr/local/share/ca-certificates/hivekit-proxy.crt'),
          active=Path('/run/hivekit/database/password')):
    database_changed = write(root / 'database-password', Path(password).read_bytes())
    trust_changed = write(trust, Path(certificate).read_bytes(), 0o644)
    if trust_changed:
        subprocess.run(['update-ca-certificates'], stdout=subprocess.DEVNULL, check=True)
    return {'changed': database_changed or trust_changed,
            'reload_required': trust_changed or not active.exists() or active.read_bytes() != Path(password).read_bytes()}


def upstream(source, destination=Path('/run/secrets/hivekit-proxy/upstream.json'),
             active=Path('/run/hivekit/proxy/wcs-upstream.json')):
    content = Path(source).read_bytes()
    changed = write(destination, content)
    return {'changed': changed,
            'reload_required': not active.exists() or active.read_bytes() != content}


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'proxy':
            result = proxy()
            if len(sys.argv) > 2:
                proxy_config = upstream(sys.argv[2])
                result = {key: result[key] or proxy_config[key] for key in result}
        else:
            result = agent(sys.argv[2], sys.argv[3])
        print(json.dumps(result))
    except Exception as error:
        print(f'Inference security configuration failed ({type(error).__name__})', file=sys.stderr)
        raise SystemExit(1)
