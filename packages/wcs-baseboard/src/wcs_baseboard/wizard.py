"""Publish a selection of local evaluations, resuming the same selection after interruption."""

from argparse import Namespace
from pathlib import Path
import shutil
import sys
from tempfile import mkdtemp

from huggingface_hub import HfApi, get_token
from prompt_toolkit.application import create_app_session
from prompt_toolkit.output import create_output
from prompt_toolkit.shortcuts import prompt
from requests import RequestException
from rich.console import Console
from rich.table import Table

from wcs_cli import emit

from . import evaluations, images, selection, submission, terminal
from .evidence import destination, read

PENDING = Path("workspace/.submissions")
CANDIDATE_REPOSITORY = "wcs/infer-result"


def new_plan(user, console):
    with console.status("Checking local evaluation reports and Docker images…"):
        rows, catalog, skipped = evaluations.discover()
    for reason, count in skipped.items():
        console.print(f"Skipped {count} · {reason}", style="yellow")
    if not rows:
        raise ValueError("No complete candidate evaluations with matching local images and judge-bundles")
    model, harness, selected = selection.select(rows, catalog, console)
    return dict(model=model, harness=harness, rows=selected, **selection.destinations(model, user))


def preview(plan, console):
    rows = plan["rows"]
    table = Table(title=f"{plan['model']}  ·  {plan['harness']}  ·  Judge {rows[0]['judge']}",
                  header_style="bold cyan")
    for name in ("Website", "Groups", "Score", "Report updated", "Image ID"):
        table.add_column(name)
    for row in rows:
        table.add_row(row["site"], str(row["groups"]), row["score"], row["date"],
                      row["image_id"].removeprefix("sha256:")[:12])
    console.print(table)
    console.print(f"{len(rows)} sites · {evaluations.describe(rows[0]['inputs'])}")
    console.print(f"Candidate images ({len(rows)}) → {plan['registry']}/{CANDIDATE_REPOSITORY}")
    console.print(f"Judge evidence → https://huggingface.co/datasets/{plan['dataset']}")
    console.print(f"PR files → {plan['output']} (images.json and submission.json)")
    console.print("Check images, logs, screenshots and runtime credentials before publishing. "
                  "New datasets are private. Existing public destinations publish immediately.", style="yellow")


def check_export(plan, dataset):
    sites = read(dataset / "results.json")["websites"]
    if set(sites) != {row["site"] for row in plan["rows"]}:
        raise ValueError("Exported websites changed since selection")
    for row in plan["rows"]:
        site = sites[row["site"]]
        image = site["image"]
        if (site["run_id"] != row["run"] or image["image_id"] != row["image_id"]
                or image["value"] != row["tag"] or len(site["groups"]) != row["groups"]
                or any(g["judge_model"] != row["judge"] for g in site["groups"])):
            raise ValueError(f"{row['site']}: evaluation changed since selection")
    return sites


def publish_plan(plan, work, args, console):
    dataset = work / "dataset"
    pins = work / "images.json"
    output = Path(plan["output"])

    def committed(revision):
        plan["revision"] = revision
        images.save_manifest(work / "plan.json", plan, as_json=True)

    def stage(message):
        console.print(message, style="bold cyan")
        emit("progress", phase="publish", stage=message)

    def progress(phase):
        return terminal.interactive(Namespace(command_id=phase, global_outputs=args.global_outputs,
                                              local_outputs=args.local_outputs))

    if output.resolve().is_relative_to(PENDING.resolve()):
        raise ValueError("Choose a PR directory outside the temporary publication workspace")
    with destination(output) as pr:
        if not dataset.exists():
            stage("1/4  Export evidence and recompute scores")
            with progress("export"):
                submission.export(Namespace(out=dataset, runs=[row["folder"] for row in plan["rows"]]))
        else:
            stage("1/4  Reuse exported evidence")
        sites = check_export(plan, dataset)
        metadata = Namespace(directory=dataset, dataset=plan["dataset"], model=plan["model"],
                             harness=plan["harness"], images=pins, out=pr, organization=None, name=None)
        submission.pr_metadata(metadata, submission.properties(sites))
        if not plan.get("revision"):
            stage(f"2/4  Publish {len(sites)} candidate image(s) to {plan['registry']}/{CANDIDATE_REPOSITORY}")
            ids = {row["tag"]: row["image_id"] for row in plan["rows"]}
            with progress("images"):
                images.publish(Namespace(images=list(ids), out=pins, repository=CANDIDATE_REPOSITORY),
                               registry=plan["registry"], expected_ids=ids)
        else:
            stage("2/4  Reuse the published images")
        stage("3/4  Check the pinned Hugging Face commit" if plan.get("revision")
              else "3/4  Check archives and publish the Hugging Face dataset")
        result = submission.push(metadata, revision=plan.get("revision"), on_commit=committed)
        stage("4/4  Verify local archives against matching judge-bundles")
        with progress("verify"):
            submission.recover(Namespace(action="verify", directory=pr), local_dataset=dataset)
    result["directory"] = str(output)
    return result


def publish(args):
    console = Console(stderr=True, markup=False, highlight=False)
    if not get_token():
        raise ValueError("Sign in to Hugging Face first with 'hf auth login'")
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("Use an interactive terminal for publish, or use submission export and push")
    user = HfApi(token=True).whoami()["name"]
    console.print(f"webProgramBench   ·   Signed in to Hugging Face as {user}", style="bold cyan")
    console.print("Each selected evaluation includes its candidate image. Baseboard publishes both together.")
    with create_app_session(output=create_output(stdout=sys.stderr)):
        work = None
        pending = sorted(PENDING.glob("*/plan.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if pending:
            options = []
            for path in pending:
                saved = read(path)
                options.append((path.parent, f"Resume {saved['dataset']}  ·  {len(saved['rows'])} sites  ·  {saved['registry']}"))
            work = selection.choose("Unfinished publications", [*options, (None, "Start a new publication")])
        plan = read(work / "plan.json") if work else new_plan(user, console)
        preview(plan, console)
        if prompt("Publish candidate images and judge results? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            raise KeyboardInterrupt
    if not work:
        PENDING.mkdir(parents=True, exist_ok=True)
        work = Path(mkdtemp(dir=PENDING))
        images.save_manifest(work / "plan.json", plan, as_json=True)
    try:
        result = publish_plan(plan, work, args, console)
    except (Exception, KeyboardInterrupt) as exc:
        console.print("Run submission publish again to resume this selection.", style="yellow")
        if isinstance(exc, (RequestException, RuntimeError)):
            raise ValueError(str(exc)) from exc
        raise
    shutil.rmtree(work)
    console.print("Verified. Share the images and dataset with reviewers. Submit only images.json "
                  "and submission.json in your pull request.", style="bold green")
    return result
