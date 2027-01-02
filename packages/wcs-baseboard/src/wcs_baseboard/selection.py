"""Interactive choices for a publication. Keep prompts separate from CLI output."""

from collections import defaultdict
from pathlib import Path
import re

from docker import auth
from docker.errors import DockerException
from prompt_toolkit import Application, prompt
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import FormattedTextControl, HSplit, Layout, Window
from prompt_toolkit.shortcuts import choice
from prompt_toolkit.validation import Validator
from prompt_toolkit.widgets import Label

from huggingface_hub.utils import validate_repo_id
from wcs_cli import load_settings

from . import images
from .evaluations import describe


def choose(message, options):
    return choice(message, options=options, default=options[0][0], symbol="❯")


def ask(label, default="", check=None):
    def valid(text):
        try:
            return bool(text.strip()) and (not check or bool(check(text.strip())))
        except ValueError:
            return False
    return prompt(label + "  ", default=default, validate_while_typing=False,
                  validator=Validator.from_callable(valid, error_message=f"Check {label.lower()}")).strip()


def site_prompt(sites, rows, selected, focus):
    """Return the highlighted site for history, or None when selection is complete."""
    keys = KeyBindings()

    @keys.add("up")
    @keys.add("down")
    def move(event):
        nonlocal focus
        focus = (focus + (1 if event.key_sequence[0].key == "down" else -1)) % len(sites)

    @keys.add(" ")
    def toggle(event):
        selected.symmetric_difference_update([sites[focus]])

    @keys.add("a")
    def all_sites(event):
        if len(selected) == len(sites):
            selected.clear()
        else:
            selected.update(sites)

    @keys.add("right")
    def history(event):
        if len(rows[sites[focus]]) > 1:
            event.app.exit(result=sites[focus])

    @keys.add("enter")
    def finish(event):
        if selected:
            event.app.exit()

    @keys.add("c-c")
    @keys.add("c-d")
    def cancel(event):
        event.app.exit(exception=KeyboardInterrupt())

    def lines():
        for i, site in enumerate(sites):
            if i == focus:
                yield "[SetCursorPosition]", ""
            row = rows[site][0]
            mark = "x" if site in selected else " "
            count = len(rows[site])
            suffix = f"   {count} runs ›" if count > 1 else ""
            if not row["model"] or not row["harness"]:
                suffix += "\n     " + row["tag"]
            yield ("bold fg:ansicyan" if i == focus else ""), (
                f" [{mark}] {site:<18} {row['groups']:>3}   {row['score']:<19} {row['date']}{suffix}\n"
            )

    content = FormattedTextControl(lambda: list(lines()), focusable=True, show_cursor=False)
    view = HSplit([
        Label(lambda: f" Select results ({len(selected)}/{len(sites)})   Groups    Score          Report updated"),
        Window(content, dont_extend_height=True),
        Label(" ↑↓ Move   Space Toggle   A All/none   → History   Enter Continue   Ctrl+C Cancel"),
    ])
    return Application(layout=Layout(view), key_bindings=keys, erase_when_done=True).run()


def select(rows, catalog, console):
    models = defaultdict(list)
    for row in rows:
        models[row["model"]].append(row)

    def coverage(items):
        sites = {row["site"] for row in items}
        return f"{len(sites & catalog)}/{len(catalog)} sites" if catalog else f"{len(sites)} sites"

    key = choose("Select a candidate model", [
        (k, f"{k or 'Imported / unknown model'}   {coverage(items)}") for k, items in models.items()
    ])
    model = key or ask("Candidate model")
    configs = defaultdict(list)
    for row in models[key]:
        configs[row["harness"], row["judge"], row["inputs"]].append(row)
    options = [(k, f"{k[0] or 'Unknown harness'}  /  {k[1]}  /  {describe(k[2])}   {coverage(items)}")
               for k, items in configs.items()]
    config = options[0][0] if len(options) == 1 else choose("Select Harness, judge and inputs", options)
    harness = config[0] or ask("Harness")
    by_site = defaultdict(list)
    for row in configs[config]:
        by_site[row["site"]].append(row)
    sites = sorted(by_site)
    if missing := sorted(catalog - by_site.keys()):
        console.print("No eligible result: " + ", ".join(missing), style="yellow")
    selected = set(sites) & catalog if catalog else set(sites)
    if extra := sorted(set(sites) - selected):
        console.print("Outside this release, initially unchecked: " + ", ".join(extra), style="yellow")
    focus = 0
    while site := site_prompt(sites, by_site, selected, focus):
        focus = sites.index(site)
        history = by_site[site]
        index = choose(f"Select a run for {site}", [
            (i, f"{r['date']}  {r['score']}  {r['groups']} groups  {r['run']}  {r['tag']}")
            for i, r in enumerate(history)
        ])
        history.insert(0, history.pop(index))
        selected.add(site)
    return model, harness, [by_site[site][0] for site in sites if site in selected]


def registry_default():
    if configured := load_settings(Path.cwd()).values.get(images.REGISTRY):
        return configured
    try:
        account = auth.load_config().resolve_authconfig("ghcr.io") or {}
    except DockerException:
        # The user may be publishing to a different registry.
        account = {}
    username = account.get("username") or account.get("Username") or ""
    return "ghcr.io/" + username.lower()


def destinations(model, user):
    registry = images.registry_prefix(ask("Candidate image registry and namespace", registry_default(),
                                          images.registry_prefix))

    def valid(value):
        validate_repo_id(value)
        return "/" not in value and value[0].isalnum()

    owner = ask("Hugging Face namespace", user, valid)
    slug = re.sub(r"[^a-zA-Z0-9_]+", "-", model).strip("-")[:96].rstrip("-")
    name = ask("Submission name", slug, valid)
    output = ask("PR directory", str(Path("submissions") / owner / name),
                 lambda t: not (p := Path(t).expanduser()).exists() or (p.is_dir() and not any(p.iterdir())))
    return dict(registry=registry, dataset=f"{owner}/{name}", output=str(Path(output).expanduser().absolute()))
