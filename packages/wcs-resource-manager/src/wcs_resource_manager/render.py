"""Human-readable output for resource manager commands."""

from __future__ import annotations

from typing import Any

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table


def _bytes(value: int | None) -> str:
    if value is None:
        return "—"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if amount < 1024 or unit == "PiB":
            return f"{amount:,.0f} {unit}" if unit == "B" else f"{amount:,.1f} {unit}"
        amount /= 1024
    return "—"


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}%"


def _number(value: int | None) -> str:
    return "—" if value is None else f"{value:,}"


def render(envelope: dict[str, Any], console: Console | None = None) -> None:
    console = console or Console()
    if envelope["status"] == "error":
        messages = "\n".join(escape(error["message"]) for error in envelope["errors"])
        console.print(Panel(messages, title="Resource manager error", border_style="red"))
        return

    if envelope["command"] == "ledger.migrate-sqlite-to-postgres":
        data = envelope["data"]
        console.print(f"Resource ledger migrated from {data['source']}", markup=False)
        for table, count in data["table_counts"].items():
            console.print(f"{table}: {count}", markup=False)
        return
    if envelope["command"] == "compose.parse":
        _render_compose(envelope, console)
        return
    if envelope["command"] == "compose.actual":
        _render_actual(envelope, console)
        return
    if envelope["command"] == "compose.conflicts":
        _render_conflicts(envelope, console)
        return
    if envelope["command"] in ("compose.render", "compose.release"):
        data = envelope["data"]
        console.print(Panel("Compose resource " + ("render" if envelope["command"] == "compose.render" else "release"), border_style="cyan"))
        if envelope["status"] == "conflict":
            console.print(data["reason"], markup=False)
            for blocker in data.get("blockers", data.get("conflicts", [])):
                console.print(str(blocker), markup=False)
        elif envelope["command"] == "compose.render":
            console.print(f"Reserved: {data['destination']}  reused={data['reused']}", markup=False)
            if data.get("experiment_snapshot"):
                console.print(f"Experiment snapshot: {data['experiment_snapshot']}", markup=False)
            table = Table("Group", "Project", "Compose file")
            table.columns[2].overflow = "fold"
            for project in data["projects"]:
                table.add_row(project["group"], project["name"], project["file"])
            console.print(table)
            table = Table("Allocated field", "Value")
            for column in table.columns:
                column.overflow = "fold"
            for field, value in data["assignments"].items():
                table.add_row(field, str(value))
            console.print(table)
            console.print(f"{len(data['resources'])} resources · {len(data['borrowings'])} borrowings")
            if data.get('dependencies'):
                table = Table('Dependency', 'Provider directory', 'Referenced fields')
                table.columns[1].overflow = 'fold'
                for alias, provider in data['dependencies'].items():
                    table.add_row(alias, provider['directory'], str(len(provider['references'])))
                console.print(table)
        else:
            console.print(f"Released: {data['directory']}  already_released={data['already_released']}", markup=False)
            console.print(f"{len(data['released_resources'])} resources · {data['released_borrowings_count']} borrowings released")
            console.print("Files retained for debugging. Render a new reservation before using these resources.")
        return

    host = envelope["data"]["host"]
    docker = envelope["data"]["docker"]
    title = f"[bold]Host resources[/bold]  {escape(host['hostname'])}"
    subtitle = f"{escape(envelope['generated_at'])}  ·  {envelope['status']}"
    console.print(Panel(title, subtitle=subtitle, border_style="cyan"))

    capacity = Table(title="Compute and memory", box=box.SIMPLE_HEAVY, expand=True)
    capacity.add_column("Resource", style="bold")
    capacity.add_column("Total", justify="right")
    capacity.add_column("Used", justify="right")
    capacity.add_column("Available", justify="right")
    cpu = host["cpu"]
    physical = _number(cpu["physical_cores"])
    capacity.add_row(
        "CPU",
        f"{_number(cpu['logical_cores'])} logical / {physical} physical",
        _percent(cpu["busy_percent"]),
        _percent(cpu["idle_percent"]),
    )
    for label in ("memory", "swap"):
        value = host[label]
        capacity.add_row(
            "RAM" if label == "memory" else "Swap",
            _bytes(value["total_bytes"]),
            f"{_bytes(value['used_bytes'])}  ({_percent(value['used_percent'])})",
            _bytes(value["available_bytes"]),
        )
    console.print(capacity)
    if cpu["load_average"] is not None:
        load = cpu["load_average"]
        console.print(
            f"[dim]Load average (1 / 5 / 15 min): "
            f"{load['1m']:.2f} / {load['5m']:.2f} / {load['15m']:.2f}[/dim]"
        )

    disks = Table(title="Filesystems", box=box.SIMPLE_HEAVY, expand=True)
    disks.add_column("Mount", style="bold")
    disks.add_column("Type")
    disks.add_column("Used", justify="right")
    disks.add_column("Available", justify="right")
    disks.add_column("Total", justify="right")
    disks.add_column("Used %", justify="right")
    disks.add_column("Inodes avail.", justify="right")
    for entry in host["filesystems"]:
        disks.add_row(
            escape(entry["mountpoint"]),
            escape(entry["filesystem_type"]),
            _bytes(entry["used_bytes"]),
            _bytes(entry["available_bytes"]),
            _bytes(entry["total_bytes"]),
            _percent(entry["used_percent"]),
            _number(entry["inodes"]["available"]),
        )
    console.print(disks)

    if docker["available"]:
        containers = docker["containers"]
        data_root_detail = escape(str(docker["data_root"] or "unknown"))
        if docker["data_root_filesystem"] is not None:
            data_root_detail += (
                f"  (on {escape(docker['data_root_filesystem'])}, "
                f"{_bytes(docker['data_root_available_bytes'])} available)"
            )
        console.print(
            Panel(
                "\n".join(
                    (
                        f"Server: {escape(str(docker['server_version'] or 'unknown'))}"
                        f"   Driver: {escape(str(docker['storage_driver'] or 'unknown'))}",
                        f"Data root: {data_root_detail}",
                        f"Containers: {_number(containers['running'])} running / {_number(containers['total'])} total"
                        f"   Images: {_number(docker['images']['total'])}",
                        f"Networks: {_number(docker['networks']['total'])}"
                        f"   Bridge: {_number(docker['networks']['bridge'])}"
                        f"   Volumes: {_number(docker['volumes']['total'])}",
                    )
                ),
                title="Docker daemon",
                border_style="blue",
            )
        )
    else:
        console.print(
            Panel(
                escape(docker["reason"]),
                title="Docker daemon unavailable",
                border_style="yellow",
            )
        )

    limits = host["inotify_limits"]
    if limits is not None:
        console.print(
            "[dim]Inotify limits: "
            f"instances/user {_number(limits['max_user_instances'])}, "
            f"watches/user {_number(limits['max_user_watches'])}, "
            f"queued events {_number(limits['max_queued_events'])}[/dim]"
        )
    for warning in envelope["warnings"]:
        console.print(f"[yellow]Warning:[/yellow] {escape(warning['message'])}")


def _render_compose(envelope: dict[str, Any], console: Console) -> None:
    data = envelope["data"]
    console.print(Panel(
        f"[bold]Compose resource requests[/bold]  {escape(data['project'])}\n"
        f"Source: {escape(data['source'])}",
        subtitle=f"{escape(envelope['generated_at'])}  ·  {envelope['status']}",
        border_style="cyan",
    ))
    uses: dict[str, list[str]] = {}
    for borrowing in data["borrowings"]:
        actor = borrowing["service"] or "project"
        description = f"{actor}: {borrowing['usage']}"
        if borrowing["access"]:
            description += f" ({borrowing['access']})"
        if borrowing["target"]:
            description += f" → {borrowing['target']}"
        uses.setdefault(borrowing["resource_id"], []).append(description)

    table = Table(title=f"{len(data['resources'])} resources · {len(data['borrowings'])} borrowings", box=box.SIMPLE_HEAVY, expand=True)
    table.add_column("Kind", style="bold")
    table.add_column("Scope")
    table.add_column("Resource key")
    table.add_column("Used by")
    for resource in data["resources"]:
        details = "\n".join(escape(value) for value in uses.get(resource["id"], []))
        table.add_row(
            escape(resource["kind"]),
            escape(resource["scope"]),
            escape(resource["key"]),
            details,
        )
    console.print(table)
    for warning in envelope["warnings"]:
        console.print(f"[yellow]Warning:[/yellow] {escape(warning['message'])}")


def _render_actual(envelope: dict[str, Any], console: Console) -> None:
    data = envelope["data"]
    selected = data["project"] or "all Compose projects"
    daemon = data["daemon"]["name"] or data["daemon"]["id"] or "unknown daemon"
    console.print(Panel(
        f"[bold]Actual Compose resources[/bold]  {escape(selected)}\n"
        f"Docker daemon: {escape(daemon)}",
        subtitle=f"{escape(envelope['generated_at'])}  ·  {envelope['status']}",
        border_style="cyan",
    ))
    console.print(
        f"{len(data['networks'])} networks · {len(data['containers'])} containers · "
        f"{len(data['volumes'])} volumes"
    )

    networks = Table(title="Networks and allocated subnets", box=box.SIMPLE_HEAVY, expand=True)
    networks.add_column("Network", style="bold")
    networks.add_column("Owner")
    networks.add_column("Subnet / gateway / IP range")
    networks.add_column("Endpoints (shown/all)", justify="right")
    for network in data["networks"]:
        blocks = "\n".join(
            f"{block['subnet']}  gw {block['gateway'] or '—'}  range {block['ip_range'] or '—'}"
            for block in network["subnets"]
        ) or "—"
        networks.add_row(
            escape(network["name"]),
            escape(network["project"] or "external / unmanaged"),
            escape(blocks),
            f"{len(network['endpoints'])}/{network['total_endpoint_count']}",
        )
    console.print(networks)

    containers = Table(title="Containers and actual addresses", box=box.SIMPLE_HEAVY, expand=True)
    containers.add_column("Container", style="bold")
    containers.add_column("Service / state")
    containers.add_column("Network → IP")
    containers.add_column("Published host ports")
    for container in data["containers"]:
        addresses = "\n".join(
            f"{network['name']} → {network['ipv4_address'] or network['ipv6_address'] or '—'}"
            for network in container["networks"]
        ) or "—"
        ports = "\n".join(
            f"{port['protocol']}/{port['host_ip']}:{port['host_port']} → {port['container_port']}"
            for port in container["ports"]
        ) or "—"
        containers.add_row(
            escape(container["name"]),
            escape(f"{container['service'] or '—'} / {container['state'] or '—'}"),
            escape(addresses),
            escape(ports),
        )
    console.print(containers)

    volumes = Table(title="Docker volumes", box=box.SIMPLE_HEAVY, expand=True)
    volumes.add_column("Volume", style="bold")
    volumes.add_column("Owner")
    volumes.add_column("Driver")
    volumes.add_column("Mountpoint / bind source")
    for volume in data["volumes"]:
        volumes.add_row(
            escape(volume["name"]),
            escape(volume["project"] or "external / unmanaged"),
            escape(volume["driver"] or "—"),
            escape(volume["bind_source"] or volume["mountpoint"] or "—"),
        )
    console.print(volumes)

    mounts = Table(title="Container mounts", box=box.SIMPLE_HEAVY, expand=True)
    mounts.add_column("Container")
    mounts.add_column("Type")
    mounts.add_column("Source")
    mounts.add_column("Access")
    mounts.add_column("Target")
    for container in data["containers"]:
        for mount in container["mounts"]:
            mounts.add_row(
                escape(container["name"]),
                escape(str(mount["type"] or "—")),
                escape(str(mount["name"] or mount["source"] or "—")),
                "read" if mount["read_only"] else "write",
                escape(str(mount["target"] or "—")),
            )
    console.print(mounts)
    for warning in envelope["warnings"]:
        console.print(f"[yellow]Warning:[/yellow] {escape(warning['message'])}")


def _render_conflicts(envelope: dict[str, Any], console: Console) -> None:
    data = envelope["data"]
    planned = data["planned"]
    console.print(Panel(
        f"[bold]Compose resource conflicts[/bold]  {escape(planned['project'])}\n"
        f"Source: {escape(planned['source'])}",
        subtitle=f"{escape(envelope['generated_at'])}  ·  {envelope['status']}",
        border_style="red" if data["conflicts"] else "green",
    ))
    console.print(
        f"{planned['resource_count']} planned resources · "
        f"{data['observed']['network_count']} Docker networks checked · "
        f"{data['conflict_count']} conflicts"
    )
    table = Table(title="Conflicts", box=box.SIMPLE_HEAVY, expand=True)
    table.add_column("Rule", style="bold")
    table.add_column("Planned resource")
    table.add_column("Existing resource")
    table.add_column("Owner")
    for item in data["conflicts"]:
        current = item["existing"]
        owner = current["project"] or "external / unmanaged"
        if current["service"]:
            owner += f" / {current['service']}"
        table.add_row(
            escape(item["code"]),
            escape(item["planned"]["key"]),
            escape(current["key"]),
            escape(owner),
        )
    console.print(table)
    for warning in envelope["warnings"]:
        console.print(f"[yellow]Warning:[/yellow] {escape(warning['message'])}")
