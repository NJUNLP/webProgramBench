"""Interactive Baseboard output, scoped to one CLI invocation."""

from contextlib import contextmanager
from contextvars import ContextVar
import sys

from rich.console import Console, Group
from rich.live import Live
from rich.progress import (
    BarColumn, DownloadColumn, MofNCompleteColumn, Progress, TextColumn,
    TimeElapsedColumn, TransferSpeedColumn,
)
from rich.spinner import Spinner
from rich.table import Column
from rich.text import Text

_active = ContextVar("baseboard_display", default=None)


class Display:
    def __init__(self, console, command):
        self.console = console
        self.title = command.replace(".", " ").replace("-", " ").title()
        self.overall = Progress(
            TextColumn("[bold cyan]WCS[/]  {task.description}"), BarColumn(),
            MofNCompleteColumn(), TimeElapsedColumn(), console=console, auto_refresh=False,
        )
        self.current = Spinner("dots", text=Text(self.title), style="cyan")
        self.layers = Progress(
            TextColumn("{task.description}", markup=False, style="dim"),
            BarColumn(), DownloadColumn(), TransferSpeedColumn(),
            console=console, auto_refresh=False,
        )
        self.pulls = Progress(
            TextColumn("{task.description}", markup=False, table_column=Column(no_wrap=True, overflow="ellipsis")),
            TextColumn("{task.fields[status]}", markup=False, style="cyan",
                       table_column=Column(max_width=30, no_wrap=True, overflow="ellipsis")),
            BarColumn(bar_width=14), DownloadColumn(),
            console=console, auto_refresh=False,
        )
        self.pull_tasks = {}
        self.tasks = {}
        self.cached = False
        details = self.pulls if command == "image.pull" else Group(self.current, self.layers)
        self.live = Live(
            Group(self.overall, details), console=console,
            transient=True, refresh_per_second=6, redirect_stdout=False, redirect_stderr=False,
        )

    def render(self, result):
        if result["errors"]:
            for error in result["errors"]:
                self.console.print(error["message"], style="bold red", markup=False)
        elif result["command"].startswith("image."):
            data = result["data"]
            count = len(data["images"])
            summary = data["registry"]
            if count:
                summary = "1 image" if count == 1 else f"{count} images"
            self.console.print(f"✓ {self.title}  {summary}  ·  {data['manifest']}",
                               style="bold green", markup=False)
        else:
            value = result["data"]
            state = value["state"]
            color = "green" if state == "running" else "yellow"
            self.console.print(f"● {value['container']}  {state}", style=f"bold {color}", markup=False)
            if address := value["address"]:
                self.console.print(f"  {address['host']}:{address['port']}", markup=False)
            for db in value.get("databases", ()):
                self.console.print(f"  {db['name']}  ·  {db['user']}", markup=False)

    def layer(self, event):
        key, status = event.get("id"), event.get("status")
        if not key or not status:
            return
        detail = event.get("progressDetail") or {}
        total, current = detail.get("total"), detail.get("current")
        previous = self.tasks.get(key)
        if previous and (previous[0] != status or current is None):
            self.layers.remove_task(previous[1])
            del self.tasks[key]
        if current is None:
            return
        if key not in self.tasks:
            task = self.layers.add_task(f"{key[:12]}  {status}", total=total)
            self.tasks[key] = status, task
        self.layers.update(self.tasks[key][1], completed=current, total=total)

    def track(self, names):
        task = self.overall.add_task(self.title, total=len(names))
        for name in names:
            self.current.update(text=Text(name, overflow="ellipsis", no_wrap=True))
            for _, layer in self.tasks.values():
                self.layers.remove_task(layer)
            self.tasks.clear()
            self.cached = False
            self.live.refresh()
            yield name
            self.overall.advance(task)
            badge = ("  ↺  Cached  ", "cyan") if self.cached else ("  ✓  ", "green")
            self.console.print(Text.assemble(badge, name), no_wrap=True, overflow="ellipsis")


@contextmanager
def interactive(args):
    if args.global_outputs or args.local_outputs or not sys.stdout.isatty():
        yield None
        return
    console = Console(highlight=False)
    if not console.is_interactive:
        yield None
        return
    view = Display(console, args.command_id)
    with view.live:
        token = _active.set(view)
        try:
            yield view
        finally:
            _active.reset(token)


def track(names):
    view = _active.get()
    return view.track(names) if view else names


def cached():
    if view := _active.get():
        view.cached = True


def stage(message):
    if view := _active.get():
        view.current.update(text=Text(message))


def begin_pulls(total):
    if view := _active.get():
        view.pull_total = view.overall.add_task(view.title, total=total)


def begin_pull(local):
    if view := _active.get():
        view.pull_tasks[local] = view.pulls.add_task(local, status="Checking", total=None)


def end_pull(local, *, cached=False, failed=False):
    if view := _active.get():
        view.pulls.remove_task(view.pull_tasks.pop(local))
        view.overall.advance(view.pull_total)
        badge = ("  ↺  Cached  ", "cyan") if cached else ("  ✓  ", "green")
        if failed:
            badge = ("  ✗  ", "red")
        view.console.print(Text.assemble(badge, local), no_wrap=True, overflow="ellipsis")


def layer(event, local=None):
    if view := _active.get():
        if local is None:
            view.layer(event)
        elif status := event.get("status"):
            # Keep one row per image, showing its most recently active layer.
            detail = event.get("progressDetail") or {}
            key = (event.get("id") or "")[:12]
            view.pulls.update(view.pull_tasks[local], status=f"{key} {status}".strip(),
                              completed=detail.get("current", 0), total=detail.get("total"))
