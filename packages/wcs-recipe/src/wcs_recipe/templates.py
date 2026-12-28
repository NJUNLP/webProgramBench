"""Shared template semantics for assembly and downstream resource rendering.

These names expose the same implementation used by assembly, rather than a
second template language. References deliberately stay deferred until their
source has no automatic expressions.
"""

from .assembly import (
    _auto_kind as auto_kind,
    _expression as expression,
    _lookup as lookup,
    _pointer as pointer,
    _resolve as resolve_references,
    _target as reference_target,
    _walk as walk,
)

__all__ = ["auto_kind", "expression", "lookup", "pointer", "resolve_references", "reference_target", "walk", "set_value"]


def set_value(models, group, parts, value):
    node = models[group]
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    if isinstance(node, list):
        node[int(parts[-1])] = value
    else:
        node[parts[-1]] = value
