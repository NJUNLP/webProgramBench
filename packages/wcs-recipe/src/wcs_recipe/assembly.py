"""Native Compose merging and deterministic reference resolution."""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml.error import YAMLError
from wcs_cli import emit

from .compose import ComposeConfigError, compose_config
from .yaml_io import MergeTag, check_tree, dump_yaml, load_yaml, load_yaml_bytes


class RecipeError(Exception):
    """An input, Compose, reference or export error with a stable CLI code."""

    def __init__(self, message: str, code: str = "recipe_invalid"):
        super().__init__(message)
        self.code = code


@dataclass
class Assembly:
    experiment: Path
    projects: dict[str, dict[str, Any]]
    fragments: dict[str, list[Path]]
    variables: list[str]
    experiment_bytes: bytes = b""
    experiment_snapshot: Path | None = None
    automatic_resources: list[dict[str, Any]] = field(default_factory=list)
    references: list[dict[str, Any]] = field(default_factory=list)
    files: dict[str, Path] = field(default_factory=dict)
    dependencies: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "experiment": str(self.experiment),
            "experiment_snapshot": str(self.experiment_snapshot) if self.experiment_snapshot else None,
            "projects": {
                project: {
                    "fragments": [str(path) for path in self.fragments[project]],
                    "compose": compose,
                    **({"file": str(self.files[project])} if project in self.files else {}),
                }
                for project, compose in self.projects.items()
            },
            "variables": self.variables,
            "automatic_resources": self.automatic_resources,
            "references": self.references,
            "project_names_pending": list(self.projects),
            **({"dependencies": self.dependencies} if self.dependencies else {}),
        }


_GROUP = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_PLACEHOLDER = re.compile(r"\{\{\s*(auto(?::[^{}\s]+)?|var:[A-Za-z0-9_.-]+|ref:[^{}\s]+)\s*\}\}\Z")


def _pointer(parts: tuple[str, ...]) -> str:
    return "".join("/" + part.replace("~", "~0").replace("/", "~1") for part in parts)


def _expression(value: Any, location: str) -> str | None:
    if not isinstance(value, str):
        return None
    match = _PLACEHOLDER.fullmatch(value)
    if match:
        return match[1]
    if "{{" in value or "}}" in value:
        raise RecipeError(f"{location}: unknown placeholder or placeholder embedded in a string; use an entire scalar")
    # $$ is Compose's literal-dollar escape; implicit shell interpolation is not an input source.
    if re.search(r"\$(?:\{|[A-Za-z_])", value.replace("$$", "")):
        raise RecipeError(f"{location}: Compose environment interpolation is unsupported; use var: or literal values")
    return None


def _walk(value: Any, parts: tuple[str, ...] = ()):
    if isinstance(value, MergeTag):
        yield from _walk(value.value, parts)
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _walk(child, (*parts, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk(child, (*parts, str(index)))
    else:
        yield parts, value


def _read(path: Path) -> dict[str, Any]:
    try:
        value = load_yaml(path)
        check_tree(value, str(path))
    except (OSError, YAMLError, ValueError, RecursionError) as exc:
        raise RecipeError(f"{path}: {exc}") from exc
    if not isinstance(value, dict):
        raise RecipeError(f"{path}: expected a YAML mapping")
    return value


def _variables(value: Any, variables: dict, used: set[str], source: Path, parts: tuple[str, ...] = ()) -> Any:
    if isinstance(value, MergeTag):
        return MergeTag(value.tag, _variables(value.value, variables, used, source, parts))
    if isinstance(value, dict):
        return {key: _variables(child, variables, used, source, (*parts, key)) for key, child in value.items()}
    if isinstance(value, list):
        return [_variables(child, variables, used, source, (*parts, str(index))) for index, child in enumerate(value)]
    location = str(source) + "#" + _pointer(parts)
    expression = _expression(value, location)
    if expression and expression.startswith("var:"):
        key = expression[4:]
        if key not in variables:
            raise RecipeError(f"{location}: undefined experiment variable {key!r}")
        used.add(key)
        return copy.deepcopy(variables[key])
    return value


def _path(value: Any, base: Path) -> Any:
    if not isinstance(value, str) or _expression(value, str(base)):
        return value
    if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*://", value) or value.startswith(("service:", "docker-image:", "git@")):
        return value
    return str((base / value).resolve())


def _untag(value: Any) -> Any:
    return value.value if isinstance(value, MergeTag) else value


def _mapping(value: Any) -> dict:
    value = _untag(value)
    return value if isinstance(value, dict) else {}


def _rebase(fragment: dict, original: dict, source: Path, experiment: Path) -> None:
    def path(value: Any, before: Any) -> Any:
        if isinstance(value, MergeTag):
            return MergeTag(value.tag, path(value.value, before.value if isinstance(before, MergeTag) else before))
        expression = _expression(before, str(source))
        base = experiment.parent if expression and expression.startswith("var:") else source.parent
        return _path(value, base)

    for name, service in _mapping(fragment.get("services")).items():
        service = _untag(service)
        if not isinstance(service, dict):
            continue  # Native Compose provides the schema diagnostic.
        old = _mapping(_mapping(original.get("services")).get(name))
        mounts = service.get("volumes") or []
        old_mounts = old.get("volumes") or []
        if isinstance(mounts, MergeTag):
            mounts = mounts.value
        if isinstance(old_mounts, MergeTag):
            old_mounts = old_mounts.value
        if isinstance(mounts, list):
            short = [
                (index, _untag(mount))
                for index, mount in enumerate(mounts)
                if isinstance(_untag(mount), str)
            ]
            if short:
                try:
                    native = compose_config(
                        ["-"], symbolic=True, cwd=source.parent,
                        content=dump_yaml({"services": {"paths": {
                            "image": "scratch", "network_mode": "none",
                            "volumes": [value for _, value in short],
                        }}}).encode(),
                    )["services"]["paths"]["volumes"]
                except ComposeConfigError as exc:
                    raise RecipeError(f"{source}: {exc}", "compose_failed") from exc
                for (index, _), mount in zip(short, native, strict=True):
                    if isinstance(mounts[index], MergeTag):
                        mounts[index].value = mount
                    else:
                        mounts[index] = mount
            for index, mount in enumerate(mounts):
                mount = _untag(mount)
                before = old_mounts[index] if isinstance(old_mounts, list) and index < len(old_mounts) else None
                before = _untag(before)
                if isinstance(mount, dict) and mount.get("type") == "bind" and "source" in mount:
                    mount["source"] = path(mount["source"], before.get("source") if isinstance(before, dict) else before)
        for field_name in ("env_file", "label_file"):
            if field_name not in service:
                continue
            value_node = service[field_name]
            values = _untag(value_node)
            old_values = _untag(old.get(field_name))
            if isinstance(values, str):
                rebased = path(values, old_values)
                if isinstance(value_node, MergeTag):
                    value_node.value = rebased
                else:
                    service[field_name] = rebased
            elif isinstance(values, list):
                for index, item in enumerate(values):
                    before = old_values[index] if isinstance(old_values, list) and index < len(old_values) else None
                    if isinstance(item, dict) and "path" in item:
                        item["path"] = path(item["path"], before.get("path") if isinstance(before, dict) else None)
                    elif isinstance(item, str):
                        values[index] = path(item, before)
        build = _untag(service.get("build"))
        old_build = _untag(old.get("build"))
        if isinstance(build, str):
            rebased = path(build, old_build)
            if isinstance(service["build"], MergeTag):
                service["build"].value = rebased
            else:
                service["build"] = rebased
        elif isinstance(build, dict):
            if "context" in build:
                build["context"] = path(build["context"], old_build.get("context") if isinstance(old_build, dict) else None)
            contexts = build.get("additional_contexts")
            if isinstance(contexts, dict):
                for key, value in contexts.items():
                    contexts[key] = _path(value, source.parent)
            # Dockerfile is relative to build.context, not the fragment directory.
    for section in ("configs", "secrets"):
        for name, item in _mapping(fragment.get(section)).items():
            item = _untag(item)
            if isinstance(item, dict) and "file" in item:
                before = _mapping(_mapping(original.get(section)).get(name))
                item["file"] = path(item["file"], before.get("file"))


def _fragment(path: Path, experiment: Path, variables: dict, used: set[str]) -> dict:
    original = _read(path)
    for section in ("services", "networks", "volumes", "configs", "secrets"):
        value = original.get(section)
        if isinstance(value, MergeTag) and value.tag == "!reset":
            continue
        if value is not None and not isinstance(_untag(value), dict):
            raise RecipeError(f"{path}#/{section}: expected a mapping")
    if "name" in original:
        raise RecipeError(f"{path}#/name: fragments must omit name; it is assigned after resource allocation")
    if "include" in original:
        raise RecipeError(f"{path}#/include: nested includes are unsupported in this version")
    # Anchors have already been expanded by the YAML loader; extension definitions are not resources.
    for key in list(original):
        if key.startswith("x-"):
            del original[key]
    for name, service in _mapping(original.get("services")).items():
        if isinstance(service, MergeTag) and service.tag == "!reset":
            continue
        service = _untag(service)
        if not isinstance(service, dict):
            raise RecipeError(f"{path}#/services/{name}: expected a service mapping")
        if isinstance(service, dict):
            if "extends" in service or "profiles" in service:
                raise RecipeError(f"{path}#/services/{name}: extends and profiles are unsupported in this version")
            environment = service.get("environment")
            if isinstance(environment, dict) and any(v is None for v in environment.values()):
                raise RecipeError(f"{path}#/services/{name}/environment: implicit host environment values are unsupported")
            if isinstance(environment, list) and any(isinstance(v, str) and "=" not in v for v in environment):
                raise RecipeError(f"{path}#/services/{name}/environment: use explicit KEY=value entries")
    value = _variables(original, variables, used, path)
    for name, service in _mapping(value.get("services")).items():
        service = _untag(service)
        if not isinstance(service, dict):
            continue
        environment = service.get("environment")
        if isinstance(environment, dict) and any(v is None for v in environment.values()):
            raise RecipeError(f"{path}#/services/{name}/environment: implicit host environment values are unsupported")
    _rebase(value, original, path, experiment)
    return value


def _merge(project: str, fragments: list[dict]) -> dict:
    with tempfile.TemporaryDirectory(prefix="wcs-recipe-") as temporary:
        files = []
        for index, fragment in enumerate(fragments):
            path = Path(temporary) / f"{index}.yaml"
            path.write_text(dump_yaml(fragment), encoding="utf-8")
            files.append(path)
        try:
            return compose_config(files, symbolic=True)
        except ComposeConfigError as exc:
            raise RecipeError(f"{project}: {exc}", "compose_failed") from exc


def _target(expression: str, location: str) -> tuple[str, tuple[str, ...]]:
    group, separator, pointer = expression[4:].partition("#")
    scopes = group.split("/")
    if len(scopes) not in (1, 2) or not all(_GROUP.fullmatch(scope) for scope in scopes) or not separator or (pointer and not pointer.startswith("/")):
        raise RecipeError(f"{location}: invalid ref; expected project#/JSON/Pointer or dependency/project#/JSON/Pointer")
    parts = pointer[1:].split("/") if pointer else []
    if any(re.search(r"~(?![01])", part) for part in parts):
        raise RecipeError(f"{location}: invalid JSON Pointer escape")
    return group, tuple(part.replace("~1", "/").replace("~0", "~") for part in parts)


def _lookup(models: dict, group: str, parts: tuple[str, ...]) -> Any:
    location = group + "#" + _pointer(parts)
    if group not in models:
        raise RecipeError(f"{location}: referenced project does not exist")
    value = models[group]
    for part in parts:
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", part) and int(part) < len(value):
            value = value[int(part)]
        else:
            raise RecipeError(f"{location}: referenced field does not exist")
    return value


def _has_pending(value: Any) -> bool:
    return any(_expression(child, _pointer(parts)) is not None for parts, child in _walk(value))


def _resolve(models: dict, *, dependencies: dict | None = None) -> dict:
    cache: dict[tuple[str, tuple[str, ...]], Any] = {}
    active: list[tuple[str, tuple[str, ...]]] = []

    def resolve(group: str, parts: tuple[str, ...]) -> Any:
        key = group, parts
        location = group + "#" + _pointer(parts)
        if key in cache:
            return copy.deepcopy(cache[key])
        if key in active:
            chain = " -> ".join(g + "#" + _pointer(p) for g, p in [*active, key])
            raise RecipeError(f"{location}: circular reference: {chain}", "reference_cycle")
        active.append(key)
        value = _lookup(models, group, parts)
        if isinstance(value, dict):
            resolved = {k: resolve(group, (*parts, k)) for k in value}
        elif isinstance(value, list):
            resolved = [resolve(group, (*parts, str(i))) for i in range(len(value))]
        else:
            expression = _expression(value, location)
            if expression and expression.startswith("ref:"):
                target_group, target_parts = _target(expression, location)
                if "/" in target_group and target_group not in models:
                    alias = target_group.split("/", 1)[0]
                    if alias not in (dependencies or {}):
                        raise RecipeError(f"{location}: undeclared experiment dependency {alias!r}")
                    # Only render reads external frozen models. In particular,
                    # do not turn their pending fields into new auto requests.
                    resolved = value
                else:
                    target_value = resolve(target_group, target_parts)
                    resolved = value if _has_pending(target_value) else target_value
            else:
                resolved = value
        active.pop()
        cache[key] = resolved
        return copy.deepcopy(resolved)

    return {group: resolve(group, ()) for group in models}


def _auto_kind(model: dict, parts: tuple[str, ...], expression: str, location: str) -> str:
    kind = None
    if len(parts) == 3 and parts[0] == "networks" and parts[2] == "name":
        if (model["networks"][parts[1]] or {}).get("external"):
            raise RecipeError(f"{location}: an external network needs an existing name or a ref to its creator")
        kind = "network_name"
    elif len(parts) == 6 and parts[0] == "networks" and parts[2:4] == ("ipam", "config"):
        kind = {"subnet": "subnet", "gateway": "gateway"}.get(parts[5])
    elif len(parts) == 5 and parts[0] == "services" and parts[2] == "networks" and parts[4] == "ipv4_address":
        kind = "ipv4_address"
    elif len(parts) == 3 and parts[0] == "services" and parts[2] == "user":
        kind = "runtime_user"
    elif len(parts) == 5 and parts[0] == "services" and parts[2] == "ports" and parts[4] == "published":
        kind = "host_port"
    elif len(parts) == 3 and parts[0] == "volumes" and parts[2] == "name":
        if (model["volumes"][parts[1]] or {}).get("external"):
            raise RecipeError(f"{location}: an external volume needs an existing name or a ref")
        kind = "volume_name"
    elif len(parts) == 5 and parts[0] == "services" and parts[2] == "volumes" and parts[4] == "source":
        mount = model["services"][parts[1]]["volumes"][int(parts[3])]
        if mount.get("type") == "bind":
            kind = "bind_path"
    if kind is None:
        raise RecipeError(f"{location}: auto is unsupported at this Compose field")
    if ":" in expression:
        argument = expression.split(":", 1)[1]
        if kind == "bind_path":
            path = Path(argument)
            if path.is_absolute() or not path.parts or ".." in path.parts:
                raise RecipeError(f"{location}: auto bind path must stay within the rendered directory")
            return kind
        if kind not in ("subnet", "ipv4_address"):
            raise RecipeError(f"{location}: auto constraints are only supported for subnet prefixes and IPv4 offsets")
        if not argument.isdecimal():
            raise RecipeError(f"{location}: invalid {kind} constraint {argument}")
        constraint = int(argument)
        if (kind == "subnet" and not 0 <= constraint <= 32) or (kind == "ipv4_address" and not 0 < constraint < 2**32):
            raise RecipeError(f"{location}: invalid {kind} constraint {constraint}")
    return kind


def parse_experiment(content: bytes, path: str | Path) -> dict:
    """Shared experiment structure parser; business fields belong to workflows."""
    try:
        experiment = load_yaml_bytes(content)
        check_tree(experiment, str(path))
    except (UnicodeError, YAMLError, ValueError, RecursionError) as exc:
        raise RecipeError(f"{path}: {exc}") from exc
    if not isinstance(experiment, dict):
        raise RecipeError(f"{path}: expected a YAML mapping")
    # Business fields belong to consuming workflows. Keep their original bytes
    # in experiment.yaml without treating them as Compose templates.
    groups = experiment.get("projects")
    variables = experiment.get("variables", {})
    dependencies = experiment.get("dependencies", {})
    if not isinstance(groups, dict) or not groups:
        raise RecipeError(f"{path}#/projects: expected a nonempty mapping")
    if not isinstance(variables, dict):
        raise RecipeError(f"{path}#/variables: expected a mapping")
    if not isinstance(dependencies, dict):
        raise RecipeError(f"{path}#/dependencies: expected a mapping")
    for alias, directory in dependencies.items():
        if not isinstance(alias, str) or not _GROUP.fullmatch(alias):
            raise RecipeError(f"{path}#/dependencies: invalid dependency name {alias!r}")
        if not isinstance(directory, str) or not directory or _expression(directory, str(path)):
            raise RecipeError(f"{path}#/dependencies/{alias}: expected a literal rendered directory")
    for parts, value in _walk(variables):
        if _expression(value, str(path) + "#/variables" + _pointer(parts)):
            raise RecipeError(f"{path}#/variables: variable values must be literal values")
    for group, fragments in groups.items():
        if not _GROUP.fullmatch(group):
            raise RecipeError(f"{path}#/projects/{group}: invalid project group key")
        if not isinstance(fragments, list) or not fragments or any(not isinstance(f, str) or not f for f in fragments):
            raise RecipeError(f"{path}#/projects/{group}: expected a nonempty list of local fragment paths")
    return experiment


def load_experiment(path: str | Path) -> dict:
    """Read the experiment format without merging Compose or requiring Docker."""
    path = Path(path).resolve()
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise RecipeError(f"{path}: {exc}") from exc
    return parse_experiment(content, path)


def assemble_experiment(path: str | Path) -> Assembly:
    """Load, merge, resolve known values, and report deferred resource dependencies."""
    path = Path(path).resolve()
    try:
        experiment_bytes = path.read_bytes()
    except OSError as exc:
        raise RecipeError(f"{path}: {exc}") from exc
    experiment = parse_experiment(experiment_bytes, path)
    groups = experiment['projects']
    variables = experiment.get('variables', {})
    dependencies = {
        alias: str((path.parent / directory).resolve())
        for alias, directory in experiment.get('dependencies', {}).items()
    }
    used: set[str] = set()
    sources: dict[str, list[Path]] = {}
    models = {}
    for group, fragments in groups.items():
        emit("progress", phase="compose_project", project=group, completed=len(models), total=len(groups))
        sources[group] = [(path.parent / filename).resolve() for filename in fragments]
        models[group] = _merge(group, [_fragment(source, path, variables, used) for source in sources[group]])
    if unused := set(variables) - used:
        raise RecipeError(f"{path}#/variables: unused variables: {', '.join(sorted(unused))}")
    resolved = _resolve(models, dependencies=dependencies)
    assembly = Assembly(path, resolved, sources, sorted(used), experiment_bytes=experiment_bytes, dependencies=dependencies)
    for group, model in models.items():
        for parts, value in _walk(model):
            location = group + "#" + _pointer(parts)
            expression = _expression(value, location)
            if expression and expression.startswith("auto"):
                kind = _auto_kind(model, parts, expression, location)
                assembly.automatic_resources.append({
                    "project": group, "pointer": _pointer(parts), "kind": kind, "expression": value,
                    **({"constraint": expression.split(":", 1)[1] if kind == "bind_path" else int(expression.split(":", 1)[1])} if ":" in expression else {}),
                })
            elif expression and expression.startswith("ref:"):
                target_group, target_parts = _target(expression, location)
                assembly.references.append({
                    "project": group, "pointer": _pointer(parts),
                    "target_project": target_group, "target_pointer": _pointer(target_parts),
                    "deferred": _has_pending(_lookup(resolved, group, parts)),
                    **({"dependency": target_group.split("/", 1)[0]} if "/" in target_group else {}),
                })
    # Also check the schema after known references have changed node types.
    for group, model in resolved.items():
        try:
            _merge(group, [model])
        except RecipeError as exc:
            raise RecipeError(f"{exc} (after resolving known references)", exc.code) from exc
    return assembly


def export_assembly(assembly: Assembly, destination: str | Path) -> dict[str, Path]:
    """Export a complete group to a new directory; never overwrite existing results."""
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise RecipeError(f"{destination}: destination already exists; choose a new directory", "export_failed")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".wcs-recipe-", dir=destination.parent) as temporary:
            staged = Path(temporary) / "output"
            staged.mkdir()
            for group, model in assembly.projects.items():
                (staged / f"{group}.compose.yaml").write_text(dump_yaml(model), encoding="utf-8")
            (staged / "experiment.yaml").write_bytes(assembly.experiment_bytes)
            if assembly.dependencies:
                (staged / "dependencies.json").write_text(
                    json.dumps(assembly.dependencies, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            # mkdir exclusively reserves the destination, including against a concurrent exporter.
            destination.mkdir()
            try:
                os.replace(staged, destination)
            except OSError:
                destination.rmdir()
                raise
    except OSError as exc:
        raise RecipeError(f"{destination}: export failed: {exc}", "export_failed") from exc
    assembly.files = {group: destination / f"{group}.compose.yaml" for group in assembly.projects}
    assembly.experiment_snapshot = destination / "experiment.yaml"
    return assembly.files
