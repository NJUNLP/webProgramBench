"""Safe YAML 1.2 I/O, including Docker's two merge tags."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import SafeConstructor
from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode
from ruamel.yaml.representer import SafeRepresenter


@dataclass
class MergeTag:
    tag: str
    value: Any


class Constructor(SafeConstructor):
    pass


class Representer(SafeRepresenter):
    pass


def _construct_tag(constructor: Constructor, node: Any) -> MergeTag:
    if isinstance(node, MappingNode):
        value = constructor.construct_mapping(node, deep=True)
    elif isinstance(node, SequenceNode):
        value = constructor.construct_sequence(node, deep=True)
    elif isinstance(node, ScalarNode):
        # Tagged scalars are intentionally strings; Compose ignores the value of !reset.
        value = constructor.construct_scalar(node)
    else:
        raise ValueError("Unsupported Compose merge tag node")
    return MergeTag(node.tag, value)


def _represent_tag(representer: Representer, value: MergeTag) -> Any:
    node = representer.represent_data(value.value)
    node.tag = value.tag
    return node


for _tag in ("!reset", "!override"):
    Constructor.add_constructor(_tag, _construct_tag)
Representer.add_representer(MergeTag, _represent_tag)


def _yaml() -> YAML:
    yaml = YAML(typ="safe", pure=True)
    yaml.Constructor = Constructor
    yaml.Representer = Representer
    yaml.default_flow_style = False
    yaml.sort_base_mapping_type_on_output = False
    yaml.allow_unicode = True
    yaml.width = 110
    return yaml


def load_yaml(path: Path) -> Any:
    return _yaml().load(path)


def load_yaml_bytes(content: bytes) -> Any:
    return _yaml().load(content.decode("utf-8"))


def dump_yaml(value: Any) -> str:
    stream = io.StringIO()
    _yaml().dump(value, stream)
    return stream.getvalue()


def check_tree(value: Any, location: str, active: set[int] | None = None) -> None:
    """Reject recursive aliases, non-string keys and values outside JSON's model."""
    active = active if active is not None else set()
    if isinstance(value, (dict, list, MergeTag)):
        if id(value) in active:
            raise ValueError(f"{location}: recursive YAML alias")
        active.add(id(value))
        if isinstance(value, MergeTag):
            check_tree(value.value, location, active)
        elif isinstance(value, dict):
            for key, child in value.items():
                if not isinstance(key, str):
                    raise ValueError(f"{location}: mapping keys must be strings ({key!r})")
                check_tree(child, f"{location}/{key}", active)
        else:
            for index, child in enumerate(value):
                check_tree(child, f"{location}/{index}", active)
        active.remove(id(value))
    elif value is not None and not isinstance(value, (str, bool, int, float)):
        raise ValueError(f"{location}: unsupported YAML value {type(value).__name__}")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{location}: non-finite number")
