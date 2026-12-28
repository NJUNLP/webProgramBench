"""Business operations; one invocation produces one result for all output formats."""

import json
import codecs
import os
from pathlib import Path
import tempfile
import time
from datetime import datetime, timezone
import hashlib
from uuid import uuid4

from docker.errors import DockerException
from docker.utils import parse_repository_tag
from wcs_recipe.compose import ComposeConfigError
from wcs_resource_manager.ledger import ResourceError
from wcs_resource_manager.workspace import Workspace
from wcs_resource_manager import dependencies
from wcs_cli import emit, event_context


def _evidence(path, data):
    staged = path.with_name("." + path.name + ".writing")
    staged.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(staged, path)


def _base(workspace):
    return {
        "directory": str(workspace.directory),
        "reservation_state": workspace.batch["phase"],
        "projects": [],
    }


def commit(directory, service, settings, *, image=None):
    """Commit one managed root filesystem; mounted files retain their owner."""
    with Workspace(directory, settings) as workspace:
        with workspace.operation(shared=True):
            workspace.capture()
            source = workspace.locate(service)
            group, name = service.split('/', 1)
            artifact = workspace.directory / 'artifacts/containers' / group / name
            latest = artifact / 'commit.json'
            with workspace.ledger.target_lock(latest):
                operation_id = uuid4().hex
                operation = artifact / 'operations' / operation_id / 'result.json'
                operation.parent.mkdir(parents=True, exist_ok=True)
                tag = hashlib.sha256((str(workspace.directory) + '/' + service).encode()).hexdigest()[:16] + '-' + operation_id[:12]
                repository = 'wcs/committed'
                if image is not None:
                    repository, tag = parse_repository_tag(image)
                    tag = tag or 'latest'
                data = {
                    'schema_version': 1, 'directory': str(workspace.directory),
                    'reservation_state': workspace.batch['phase'], 'service': service,
                    'container_id': source['id'], 'image_id': None,
                    'image': repository + ':' + tag, 'record': str(latest),
                    'operation': str(operation), 'state': 'committing',
                    'created_at': datetime.now(timezone.utc).isoformat(),
                    'source': {'project': source['project'], 'compose_file': group + '.compose.yaml',
                               'compose_digest': workspace.batch['digests'][group + '.compose.yaml']},
                    'mounts_excluded': source.get('mounts', []),
                }
                _evidence(operation, data)
                emit('progress', phase='container_commit', service=service, container_id=source['id'], operation=str(operation))
                try:
                    response = workspace.client.api.commit(source['id'], repository=repository, tag=tag, pause=True)
                    data.update(image_id=response['Id'], state='committed')
                    _evidence(operation, data)
                    _evidence(latest, data)
                except BaseException as exc:
                    data['state'] = 'committed_record_failed' if data['image_id'] else 'unknown'
                    try:
                        _evidence(operation, data)
                    except OSError:
                        pass
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    raise ResourceError('commit_failed', f'Container commit failed; inspect {operation}: {exc}', data=data) from exc
                emit('progress', phase='container_committed', service=service, image_id=data['image_id'], record=str(latest))
                return data


def restart(directory, services, settings):
    """Restart selected native containers in order and observe Docker health."""
    with Workspace(directory, settings) as workspace:
        with workspace.operation():
            workspace.capture()
            targets = [(selector, workspace.locate(selector, running=True)) for selector in services]
            result = _base(workspace)
            result['restarted'] = []
            for selector, target in targets:
                emit('progress', phase='restart', service=selector)
                container = workspace.client.containers.get(target['id'])
                container.restart()
                while True:
                    container.reload()
                    state = container.attrs['State']
                    health = state.get('Health', {}).get('Status')
                    if state['Status'] != 'running' or health == 'unhealthy':
                        raise ResourceError('restart_failed', f"{selector}: {state['Status']}, health={health}", data=result)
                    if health in (None, 'healthy'):
                        break
                    time.sleep(0.2)
                result['restarted'].append(selector)
            return result


def completion_services(model):
    """Services explicitly required to finish by native Compose dependencies."""
    return {name for service in model.get('services', {}).values()
            for name, dependency in service.get('depends_on', {}).items()
            if dependency.get('condition') == 'service_completed_successfully'}


def status(directory, settings):
    with Workspace(directory, settings, readonly=True) as workspace:
        result = _base(workspace)
        inventory = workspace.observe_workspace(include_dependencies=True)
        result['dependencies'] = dependencies.describe(workspace.ledger, workspace.batch.get('dependencies', {}), inventory)
        result['consumers'] = workspace.ledger.consumer_blockers(workspace.directory)
        drift = []
        models = {}
        if workspace.batch["phase"] != "released":
            try:
                models = workspace.capture()
            except (ResourceError, ComposeConfigError, OSError) as exc:
                drift.append(
                    {
                        "code": getattr(exc, "code", "workspace_drift"),
                        "message": str(exc),
                    }
                )
        try:
            workspace.owned(inventory)
        except ResourceError as exc:
            drift.append({"code": exc.code, "message": str(exc)})
        for project in workspace.projects:
            services = []
            completion = completion_services(models.get(project['group'], {}))
            for service in workspace.batch.get("images", {}).get(project["group"], {}):
                found = [
                    c
                    for c in inventory.containers
                    if c.get("project") == project["name"]
                    and c.get("service") == service
                    and not c.get("oneoff")
                ]
                if not found:
                    services.append(
                        {
                            "service": service,
                            "state": "missing",
                            "health": "unknown",
                            "container_id": None,
                        }
                    )
                else:
                    services.extend(
                        {
                            "service": service,
                            "state": c["state"],
                            "exit_code": c.get("exit_code"),
                            "completed": service in completion and c["state"] == "exited" and c.get("exit_code") == 0,
                            "health": c["health"],
                            "container_id": c["id"],
                            "owned": c.get("workspace") == str(workspace.directory),
                            "networks": c.get("networks", []),
                            "mounts": c.get("mounts", []),
                        }
                        for c in found
                    )
            result["projects"].append({**project, "services": services})
        result["drift"] = drift
        result["unexpected_objects"] = [
            {"kind": kind, "name": obj["name"]}
            for kind, objects in (
                ("container", inventory.containers),
                ("network", inventory.networks),
                ("volume", inventory.volumes),
            )
            for obj in objects
            if obj.get("workspace") == str(workspace.directory)
            and (
                workspace.batch["phase"] == "released"
                or obj["name"] not in workspace.expected_objects()[kind]
            )
        ]
        return result


def _checked(result, action):
    if result.returncode:
        raise ResourceError(
            "docker_operation_failed",
            f"{action} failed: {result.stderr.decode(errors='replace').strip()}",
        )


def stop_project(directory, group, settings):
    """Stop one registered Compose project while keeping its resources reserved."""
    with Workspace(directory, settings) as workspace:
        with workspace.operation():
            project = next((item for item in workspace.projects if item['group'] == group), None)
            if project is None:
                raise ResourceError('project_not_found', f'No project {group!r} in {workspace.directory}')
            workspace.capture()
            emit('progress', phase='stop', project=project['name'])
            _checked(workspace.compose(project, ['stop']), f"stop {project['name']}")


def reset_project(directory, group, settings):
    """Recreate one owned project and its volumes without releasing reservations."""
    with Workspace(directory, settings) as workspace:
        with workspace.operation():
            workspace.capture()
            project = next((item for item in workspace.projects if item['group'] == group), None)
            if project is None:
                raise ResourceError('project_not_found', f'No project {group!r} in {workspace.directory}')
            consumers = workspace.ledger.consumer_blockers(workspace.directory, project['name'], references=False)
            if consumers:
                raise ResourceError('consumer_conflict', 'Project resources are borrowed by other experiments', data={'blockers': consumers}, conflict=True)
            inventory = workspace.observe_workspace(check="cleanup")
            owned = workspace.owned(inventory)
            containers = {item['id'] for item in owned['container'] if item['project'] == project['name']}
            networks = {item['name'] for item in owned['network'] if item['project'] == project['name']}
            volumes = {item['name'] for item in owned['volume'] if item['project'] == project['name']}
            for container in inventory.containers:
                if container['id'] not in containers and (
                    any(network['name'] in networks for network in container['networks'])
                    or any(mount['type'] == 'volume' and mount.get('name') in volumes for mount in container['mounts'])
                ):
                    raise ResourceError('cleanup_blocked', f'Project resources are used by {container["name"]}', conflict=True)
            for service in workspace.models[group].get('services', {}).values():
                if any(mount['type'] == 'bind' and not mount.get('read_only', False)
                       for mount in service.get('volumes', [])):
                    raise ResourceError('reset_bind_data', f'{group}: writable bind data needs an application reset operation')
            emit('progress', phase='reset', project=group, operation='down')
            _checked(workspace.compose(project, ['down', '--volumes', '--remove-orphans']), 'project reset/down')
            workspace.preflight(workspace.observe_workspace(include_dependencies=True, check="start"))
            emit('progress', phase='reset', project=group, operation='up')
            _checked(workspace.compose(project, ['up', '--detach', '--no-build', '--pull', 'never', '--wait']), 'project reset/up')
            return {'directory': str(workspace.directory), 'project': group, 'name': project['name'],
                    'reservation_state': workspace.batch['phase'], 'reset': True}


def lifecycle(command, directory, settings, *, exclude_groups=()):
    with Workspace(directory, settings) as workspace:
        phases = (
            ("reserved", "closing", "released")
            if command == "destroy"
            else ("reserved",)
        )
        with workspace.operation(phases=phases):
            result = _base(workspace)
            try:
                if command == "destroy" and workspace.batch["phase"] == "released":
                    result.update(already_released=True)
                    return result
                checks = {"up": "start", "destroy": "cleanup"}
                inventory = workspace.observe_workspace(
                    include_dependencies=command == "up", check=checks.get(command)
                )
                if command == "up":
                    order = workspace.preflight(inventory)
                    native = True
                else:
                    workspace.owned(inventory)
                    order = workspace.start_order()
                    try:
                        workspace.capture()
                        native = True
                    except (ResourceError, ComposeConfigError, OSError):
                        native = False
                    if command == "destroy":
                        workspace.cleanup_blockers(inventory)
                        workspace.begin_closing()
                        result["reservation_state"] = "closing"
                    order = list(reversed(order))
                by_name = {p["name"]: p for p in workspace.projects}
                if command == "up":
                    order = [name for name in order if by_name[name]["group"] not in exclude_groups]
                    result["start_order"] = order
                result["projects"] = [
                    {
                        "group": p["group"],
                        "name": p["name"],
                        "operation": command,
                        "completed": False,
                    }
                    for p in workspace.projects
                    if p["name"] in order
                ]
                for name in order:
                    project = by_name[name]
                    emit(
                        "progress",
                        phase=command,
                        project=name,
                        completed=sum(p["completed"] for p in result["projects"]),
                        total=len(order),
                    )
                    progress = next(p for p in result["projects"] if p["name"] == name)
                    if native:
                        args = {
                            "up": [
                                "up",
                                "--wait",
                                "--no-build",
                                "--pull",
                                "never",
                                "--no-recreate",
                            ],
                            "stop": ["stop"],
                            "destroy": ["down", "--volumes"],
                        }[command]
                        _checked(workspace.compose(project, args), f"{command} {name}")
                    else:
                        owned = (
                            workspace.cleanup_blockers(workspace.observe_workspace(check="cleanup"))
                            if command == "destroy"
                            else workspace.owned(workspace.observe_workspace())
                        )
                        progress["objects"] = []
                        for obj in owned["container"]:
                            if obj["project"] == name:
                                container = workspace.client.containers.get(obj["id"])
                                if obj["state"] in ("running", "paused", "restarting"):
                                    container.stop()
                                progress["objects"].append(
                                    {
                                        "kind": "container",
                                        "id": obj["id"],
                                        "operation": "stop",
                                    }
                                )
                        if command == "destroy":
                            for obj in owned["container"]:
                                if obj["project"] == name:
                                    workspace.client.containers.get(obj["id"]).remove()
                                    progress["objects"].append(
                                        {
                                            "kind": "container",
                                            "id": obj["id"],
                                            "operation": "remove",
                                        }
                                    )
                            for kind, collection in (
                                ("network", workspace.client.networks),
                                ("volume", workspace.client.volumes),
                            ):
                                for obj in owned[kind]:
                                    if obj["project"] == name:
                                        collection.get(
                                            obj.get("id", obj["name"])
                                        ).remove()
                                        progress["objects"].append(
                                            {
                                                "kind": kind,
                                                "name": obj["name"],
                                                "operation": "remove",
                                            }
                                        )
                    progress["completed"] = True
                    emit(
                        "progress",
                        phase=command,
                        project=name,
                        completed=sum(p["completed"] for p in result["projects"]),
                        total=len(order),
                    )
                if command == "destroy":
                    result["release"] = workspace.release()
                    result["reservation_state"] = "released"
                else:
                    observed = workspace.observe(names=workspace.expected_objects())
                    owned = workspace.owned(observed)
                    for progress in result["projects"]:
                        progress["services"] = [
                            {
                                "service": c["service"],
                                "state": c["state"],
                                "health": c["health"],
                                "container_id": c["id"],
                            }
                            for c in owned["container"]
                            if c["project"] == progress["name"]
                        ]
                return result
            except (
                ResourceError,
                DockerException,
                OSError,
                ValueError,
                ComposeConfigError,
            ) as exc:
                result["remaining"] = [
                    p["name"] for p in result["projects"] if not p["completed"]
                ]
                if isinstance(exc, ResourceError):
                    result.update(exc.data or {})
                    exc.data = result
                    raise
                raise ResourceError("operation_failed", str(exc), data=result) from exc


def up(directory, settings, *, exclude_groups=()):
    return lifecycle("up", directory, settings, exclude_groups=exclude_groups)


def stop(directory, settings):
    return lifecycle("stop", directory, settings)


def destroy(directory, settings):
    return lifecycle("destroy", directory, settings)


def _host_operand(directory, operand):
    operand = os.path.expanduser(operand)
    return operand if os.path.isabs(operand) else str(directory) + "/" + operand


def copy(direction, directory, selector, source, destination, settings):
    if source == "-" or destination == "-":
        raise ResourceError(
            "stream_not_supported", "Use file or directory operands, not a tar stream"
        )
    with Workspace(directory, settings) as workspace:
        phases = ("reserved", "closing") if direction == "out" else ("reserved",)
        with workspace.operation(shared=True, phases=phases):
            target = workspace.locate(selector)
            if direction == "in":
                effective_source = _host_operand(workspace.directory, source)
                effective_destination = target["id"] + ":" + destination
            else:
                effective_source = target["id"] + ":" + source
                effective_destination = _host_operand(workspace.directory, destination)
            result = _base(workspace)
            result.update(
                service=selector,
                container_id=target["id"],
                source=effective_source,
                destination=effective_destination,
            )
            try:
                emit(
                    "progress",
                    phase="copy." + direction,
                    service=selector,
                    source=source,
                    destination=destination,
                )
                _checked(
                    workspace.connection.run(
                        ["container", "cp", effective_source, effective_destination]
                    ),
                    "copy " + direction,
                )
            except (ResourceError, OSError) as exc:
                raise ResourceError(
                    getattr(exc, "code", "copy_failed"), str(exc), data=result
                ) from exc
            return result


def execute(directory, selector, argv, settings, *, stream_observer=None, user=None):
    if not argv:
        raise ResourceError("empty_command", "An executable is required after --")
    with Workspace(directory, settings) as workspace:
        with workspace.operation(shared=True):
            target = workspace.locate(selector, running=True)
            result = _base(workspace)
            from . import workflow_processes
            owner, workflow_context = workflow_processes.execution_context(workspace.directory, event_context())
            root = owner / "logs" / "exec"
            root.mkdir(parents=True, exist_ok=True)
            log_dir = Path(tempfile.mkdtemp(prefix="exec-", dir=root))
            stdout_path, stderr_path = log_dir / "stdout.log", log_dir / "stderr.log"
            result.update(
                service=selector,
                container_id=target["id"],
                stdout=str(stdout_path),
                stderr=str(stderr_path),
                execution_status="unknown",
                process_exit_code=None,
            )
            if workflow_context:
                result["workflow"] = workflow_context
                result['execution_token'] = str(workflow_context.get('flow_run_id', '')) + '/' + log_dir.name
            attempt = log_dir / "attempt.json"
            _evidence(attempt, result)
            decoders = {
                name: codecs.getincrementaldecoder("utf-8")(errors="replace")
                for name in ("stdout", "stderr")
            }
            # Prepare both files before submitting the process.
            with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
                try:
                    workflow_processes.check(owner, result.get('workflow', {}))
                    exec_id = workspace.client.api.exec_create(
                        target["id"], argv, stdin=False, tty=False,
                        environment={workflow_processes.TOKEN: result['execution_token']} if result.get('execution_token') else None,
                        **({'user': user} if user is not None else {}),
                    )["Id"]
                    result["exec_id"] = exec_id
                    _evidence(attempt, result)
                    workflow_processes.check(owner, result.get('workflow', {}))
                    emit(
                        "progress",
                        phase="exec",
                        service=selector,
                        exec_id=exec_id,
                        directory=str(workspace.directory),
                        stdout=str(stdout_path),
                        stderr=str(stderr_path),
                    )
                    stream = workspace.client.api.exec_start(
                        exec_id, stream=True, demux=True, tty=False
                    )
                    try:
                        workflow_processes.check(owner, result.get('workflow', {}))
                    except ResourceError:
                        from types import SimpleNamespace
                        workflow_processes.terminate(SimpleNamespace(id=result['workflow']['flow_run_id'],
                            parameters={'directory': str(owner)}))
                        raise
                    for out, err in stream:
                        for name, chunk, file in (
                            ("stdout", out, stdout),
                            ("stderr", err, stderr),
                        ):
                            if chunk:
                                file.write(chunk)
                                file.flush()
                                text = decoders[name].decode(chunk)
                                if text:
                                    emit(
                                        "log", stream=name, text=text, service=selector
                                    )
                                if stream_observer is not None:
                                    stream_observer(name, chunk)
                    for name, decoder in decoders.items():
                        tail = decoder.decode(b"", final=True)
                        if tail:
                            emit("log", stream=name, text=tail, service=selector)
                    terminal = workspace.client.api.exec_inspect(exec_id)
                    code = terminal.get("ExitCode")
                    if terminal.get("Running") or code is None:
                        raise ResourceError(
                            "execution_unknown", "Cannot confirm process completion"
                        )
                    result.update(execution_status="completed", process_exit_code=code)
                    exit_code = 0 if code == 0 else 1
                except KeyboardInterrupt:
                    result["interrupted"] = True
                    exit_code = 130
                except (DockerException, OSError, ResourceError):
                    exit_code = 1
            _evidence(log_dir / "result.json", result)
            return result, exit_code
