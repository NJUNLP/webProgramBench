"""Persistent experiment associations; no duplicate scheduler or resource state."""

from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from wcs_cli import current_settings, emit
from wcs_recipe.yaml_io import check_tree, dump_yaml, load_yaml

TASK_KINDS = ("general", "inference", "judge")


class TaskError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Task:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.path = self.directory / "task.yaml"

    @classmethod
    def open(cls, directory):
        task = cls(directory)
        task._read()
        return task

    @classmethod
    def initialize(cls, directory, *, kind=None):
        if kind is not None and kind not in TASK_KINDS:
            raise TaskError("task_invalid", f"Unknown Task kind: {kind}")
        task = cls(directory)
        task.directory.mkdir(parents=True, exist_ok=True)
        with task._lock(".task.lock"):
            if task.path.exists():
                value = task._read()
                if kind is not None and kind != value.get("kind", "general"):
                    raise TaskError("task_kind_conflict", f"{task.directory} already has a different Task kind")
            else:
                task._write({"experiments": {}, **({"kind": kind} if kind and kind != "general" else {})})
        return task

    def _read(self):
        try:
            value = load_yaml(self.path)
            check_tree(value, str(self.path))
        except (OSError, ValueError) as exc:
            raise TaskError("task_unreadable", f"Cannot read {self.path}: {exc}") from exc
        # The YAML parser's diagnostic includes the file and line for syntax errors.
        if not isinstance(value, dict) or not isinstance(value.get("experiments"), dict):
            raise TaskError("task_invalid", f"{self.path}: experiments must be a mapping")
        if value.get("kind", "general") not in TASK_KINDS:
            raise TaskError("task_invalid", f"{self.path}: unknown Task kind")
        if any(not isinstance(path, str) or not path or not Path(path).is_absolute()
               for path in value["experiments"].values()):
            raise TaskError("task_invalid", f"{self.path}: experiments must contain absolute directory paths")
        return value

    def describe(self):
        value = self._read()
        return {"directory": str(self.directory), "kind": value.get("kind", "general"),
                "experiments": value["experiments"]}

    def experiment(self, name):
        try:
            return Path(self._read()["experiments"][name]).resolve()
        except KeyError as exc:
            raise TaskError("experiment_unbound", f"{self.directory}: no experiment association {name!r}") from exc

    @contextmanager
    def _lock(self, filename):
        # This inode stays stable while task.yaml is replaced atomically.
        with (self.directory / filename).open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    @staticmethod
    def _file_key(name):
        # Derived filesystem key, never a second business identity or name limit.
        return hashlib.sha256(name.encode("utf-8")).hexdigest()

    def _association_lock(self, name):
        return self._lock(".experiment-" + self._file_key(name) + ".lock")

    def _write(self, value):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory,
                                             prefix=".task-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(dump_yaml(value))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def _associate(self, name, directory):
        with self._lock(".task.lock"):
            value = self._read()
            value["experiments"][name] = str(directory)
            self._write(value)

    def forget_experiment(self, name, directory):
        """Remove an association and its derived assembly after its owner cleans up the experiment."""
        with self._association_lock(name), self._lock('.task.lock'):
            value = self._read()
            recorded = value['experiments'].get(name)
            if recorded and Path(recorded).resolve() != Path(directory).resolve():
                raise TaskError('experiment_target_changed', 'The experiment association changed during cleanup')
            assembled = self.directory / 'assembled' / self._file_key(name)
            if assembled.is_dir():
                shutil.rmtree(assembled)
            if recorded:
                del value['experiments'][name]
                self._write(value)

    def bind_experiment(self, name, directory, settings=None):
        from wcs_resource_manager.workspace import Workspace

        directory = Path(directory).resolve()
        with self._association_lock(name):
            with Workspace(directory, settings or current_settings(), readonly=True) as workspace:
                with workspace.operation(shared=True):
                    workspace.capture()
                    workspace.read_experiment()
            self._associate(name, directory)
        emit("progress", phase="experiment_bound", name=name, directory=str(directory))
        return {"task_directory": str(self.directory), "name": name, "directory": str(directory)}

    def prepare_experiment(self, name, recipe, *, destination=None, settings=None, start=True):
        from wcs_exp import operations
        from wcs_recipe.assembly import assemble_experiment, export_assembly
        from wcs_resource_manager.compose_render import render_compose
        from wcs_resource_manager.ledger import ResourceError
        from wcs_resource_manager.workspace import Workspace

        settings = settings or current_settings()
        with self._association_lock(name):
            recorded = self._read()["experiments"].get(name)
            if recorded:
                directory = Path(recorded).resolve()
                if destination is not None and Path(destination).resolve() != directory:
                    raise TaskError("experiment_target_changed", "Use experiment bind to explicitly change this association")
            else:
                if destination is None:
                    raise TaskError("destination_required", "First preparation requires --destination/-dest")
                directory = Path(destination).resolve()
                self._associate(name, directory)
            emit("progress", phase="experiment_target", name=name, directory=str(directory))
            try:
                with Workspace(directory, settings, readonly=True) as workspace:
                    phase = workspace.batch["phase"]
            except ResourceError as exc:
                if exc.code != "reservation_not_found":
                    raise
                phase = None
            if phase == "closing":
                raise ResourceError("invalid_reservation_state", "Workspace is closing; finish destroy or release")
            released = phase == "released"
            if released and (directory.exists() or directory.is_symlink()):
                raise ResourceError("invalid_reservation_state",
                                    "Workspace is released; explicitly clean the old result or prepare and bind a new target")
            assembled = self.directory / "assembled" / self._file_key(name)
            reused = not released and (phase is not None or assembled.exists())
            if phase != "reserved":
                if released or not assembled.exists():
                    emit("progress", phase="assemble", name=name, directory=str(directory))
                    assembly = assemble_experiment(Path(recipe).resolve())
                    if released and assembled.exists():
                        shutil.rmtree(assembled)
                    export_assembly(assembly, assembled)
                render_compose(assembled, directory, settings)
            if start:
                result = operations.up(directory, settings)
            else:
                result = {"directory": str(directory), "reservation_state": "reserved", "projects": []}
        return {**result, "task_directory": str(self.directory), "name": name,
                "reused": reused, "configuration": "frozen_snapshot" if reused else "assembled_recipe"}
