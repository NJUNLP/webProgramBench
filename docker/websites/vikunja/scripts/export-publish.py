#!/usr/bin/env python3
"""Atomically exchange the active Vikunja export batch with a staged batch.

The export script builds and validates a complete batch directory in the same
writable parent as the active batch and calls this helper once:

    export-publish.py --stage /var/lib/wcs-exports/batch.XXXXXX \
                      --current /var/lib/wcs-exports/current

``current`` is the real directory behind the permanent ``/exports`` symlink.
``renameat2(RENAME_EXCHANGE)`` swaps the two directories in one syscall, so a
consumer resolving ``/exports`` sees either the previous validated package or
the complete new one, never a mix.  There is deliberately no multi-step
fallback: if the syscall is unavailable or fails, publication fails closed and
the previous package stays untouched.

The superseded package (now at the staging path) is left in place; the caller
retains it rather than deleting it while a consumer archive could still be
reading it.  This helper never removes or rewrites either directory before or
after the exchange.

Output is a single JSON document on stdout; diagnostics go to stderr.
"""

import argparse
import ctypes
import json
import os
import stat
import sys

AT_FDCWD = -100
RENAME_EXCHANGE = 1 << 1


class PublishError(RuntimeError):
    """Publication could not be completed without violating batch coherence."""


def log(message):
    print("[wcs-export-publish] %s" % message, file=sys.stderr)


def require_real_directory(path, label):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise PublishError("%s does not exist: %s" % (label, path))
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise PublishError("%s is not a real directory: %s" % (label, path))
    return info


def rename_exchange(path_a, path_b):
    """Atomically exchange two paths with renameat2(RENAME_EXCHANGE)."""
    libc = ctypes.CDLL(None, use_errno=True)
    function = getattr(libc, "renameat2", None)
    if function is None:
        raise PublishError(
            "libc does not provide renameat2; refusing a non-atomic publication"
        )
    function.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    function.restype = ctypes.c_int
    if (
        function(
            AT_FDCWD,
            os.fsencode(path_a),
            AT_FDCWD,
            os.fsencode(path_b),
            RENAME_EXCHANGE,
        )
        != 0
    ):
        code = ctypes.get_errno()
        raise PublishError(
            "renameat2(RENAME_EXCHANGE) %s <-> %s failed: %s"
            % (path_a, path_b, os.strerror(code))
        )


def publish(stage, current):
    """Exchange *stage* with *current*; return a JSON-serialisable summary."""
    stage = os.path.abspath(stage)
    current = os.path.abspath(current)
    stage_info = require_real_directory(stage, "staging directory")
    current_info = require_real_directory(current, "active package")
    if stage_info.st_dev != current_info.st_dev:
        raise PublishError(
            "staging directory and active package are on different filesystems"
        )

    rename_exchange(current, stage)
    return {"method": "exchange", "atomic": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, help="completed batch directory")
    parser.add_argument("--current", required=True, help="active batch directory")
    args = parser.parse_args(argv)

    try:
        summary = publish(args.stage, args.current)
    except (PublishError, OSError) as exc:
        log("ERROR: %s" % exc)
        return 1
    print(json.dumps(summary, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
