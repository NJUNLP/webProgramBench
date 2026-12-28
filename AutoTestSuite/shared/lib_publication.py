"""Verify a published runtime package without importing its private compiler."""

import hashlib
from pathlib import Path

from .lib_io import load_json


def verify_package(package):
    package = Path(package)
    origin = load_json(package / 'publication.json')
    for name, digest in origin['files'].items():
        if hashlib.sha256((package / name).read_bytes()).hexdigest() != digest:
            raise ValueError('Published file changed: ' + name)
    return origin
