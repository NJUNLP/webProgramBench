"""Compatibility fix for Serena 1.7.0 scanning tracked dependency symlinks.

The original ignore check returns False for every nonexistent path, including
broken symlinks. Those then reach the LSP as files and fail stat(). Ignore only
broken symlinks; retain the existing policy for other nonexistent paths.
"""
from pathlib import Path
import serena.project
path = Path(serena.project.__file__)
source = path.read_text()
old = '        if not os.path.exists(abs_path):\n            log.debug(f"Path {abs_path} does not exist, skipping ignore check")\n            return False'
new = '        if os.path.islink(abs_path) and not os.path.exists(abs_path):\n            return True\n' + old
assert source.count(old) == 1, 'Unexpected pinned Serena implementation'
path.write_text(source.replace(old, new))
