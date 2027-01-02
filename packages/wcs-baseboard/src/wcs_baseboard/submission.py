"""Export, publish and review judge evidence using pinned HF datasets."""

from contextlib import nullcontext
from functools import cache
from tempfile import TemporaryDirectory
from pathlib import Path
import re
import tarfile

from docker.errors import DockerException
from wcs_cli import SettingsError, add_output_argument, emit

from . import images, terminal


def add_commands(groups):
    root = groups.add_parser("submission", help="Publish and review judge submissions")
    actions = root.add_subparsers(dest="action", required=True)
    publish = actions.add_parser(
        "publish", help="Publish candidate images and evaluations together",
        description="Select evaluations to publish their candidate images, upload judge evidence "
                    "and prepare a verified PR directory. Sign in with docker login and hf auth login first.",
    )
    publish.set_defaults(command_id="submission.publish")
    add_output_argument(publish)
    export = actions.add_parser("export", help="Package completed candidate runs locally")
    export.add_argument("runs", nargs="+", metavar="RUN", help="Evaluation run ID or directory")
    export.add_argument("--out", required=True, type=Path, help="New HF dataset directory")
    restore = actions.add_parser("restore", help="Restore judge trees from a local dataset or pinned PR")
    restore.add_argument("directory", type=Path, help="Directory with results.json or submission.json")
    restore.add_argument("--out", type=Path, required=True, help="New directory for recovered experiments")
    prepare = actions.add_parser("prepare", help="Pin uploaded evidence and stage the two PR files")
    push = actions.add_parser("push", help="Publish an export to Hugging Face using your existing hf login")
    push.add_argument("directory", type=Path, help="Dataset directory created by submission export")
    prepare.add_argument("--revision", help="HF revision to resolve (default: main)")
    for command in (push, prepare):
        command.add_argument("--dataset", required=True, metavar="OWNER/REPO")
        command.add_argument("--images", type=Path, required=command is prepare,
                             help="Digest JSON from image publish (use with --out)")
        command.add_argument("--out", type=Path, required=command is prepare,
                             help="New PR directory (use with --images)")
        command.add_argument("--name", help="Submission name (default: dataset name)")
        command.add_argument("--organization", help="Submitting team (default: dataset owner)")
        for key in ("model", "harness"):
            command.add_argument("--" + key, help=f"Supply the {key} for imported images missing metadata")
    verify = actions.add_parser("verify", help="Download pinned evidence and recompute scores")
    verify.add_argument("directory", type=Path, help="Directory with submission.json and images.json")
    for parser, name in ((export, "export"), (push, "push"), (prepare, "prepare"),
                         (verify, "verify"), (restore, "restore")):
        parser.set_defaults(command_id=f"submission.{name}")
        add_output_argument(parser)


def summary(directory, sites, ref=None):
    return {"directory": str(directory.resolve()), **(ref or {}),
            "websites": {site: {"groups": len(row["groups"]),
                                "perfect": row["score"]["task_score"]["perfect"],
                                "total": row["score"]["task_score"]["total"]}
                         for site, row in sites.items()}}


def properties(sites):
    from .evidence import segment

    if not sites:
        raise ValueError("No evaluations in the dataset")
    values = {"model": set(), "harness": set(), "judge_model": set()}
    for site, row in sites.items():
        segment(site)
        if (row["target"] != "infer" or row["score_scope"] != "all_nodes" or not row["groups"]
                or not row["image"]["value"].startswith(f"wcs/infer-result/{site}/")):
            raise ValueError(f"{site}: expected a complete candidate evaluation")
        for field in ("model", "harness"):
            if value := row["image"].get(field):
                values[field].add(value)
        seen = set()
        for group in row["groups"]:
            role = segment(group["role"])
            if group["archive"]["file"] != f"{role}.tar.zst" or role in seen:
                raise ValueError(f"{site}/{role}: invalid or duplicate archive")
            seen.add(role)
            values["judge_model"].add(group["judge_model"])
    for field, options in values.items():
        if len(options) > 1:
            raise ValueError(f"Use a separate submission for each {field}")
    return {field: next(iter(options), None) for field, options in values.items()}


def export(args):
    from .evidence import command_logs, destination, encode, export_site, resolve_run

    with destination(args.out) as stage:
        log_index = cache(command_logs)
        sites = {}
        for value in args.runs:
            site, row = export_site(resolve_run(value), stage, log_index)
            sites[site] = row
        properties(sites)
        (stage / "results.json").write_bytes(encode({"schema_version": 2, "websites": sites}))
        (stage / "README.md").write_text(
            "# webProgramBench judge evidence\n\n"
            "See `results.json` for candidate images, publication IDs, group archives and scores. "
            "Restore each judge tree with Baseboard and the matching local judge-bundle. "
            "Runtime configurations, logs and screenshots can contain credentials. Review before sharing.\n\n"
            "| Website | Groups | Perfect nodes | Eligible nodes |\n|---|---:|---:|---:|\n"
            + "".join(f"| {site} | {row['groups']} | {row['perfect']} | {row['total']} |\n"
                      for site, row in summary(args.out, sites)["websites"].items()), encoding="utf-8")
    return summary(args.out, sites)


def dataset_url(ref):
    return f"https://huggingface.co/datasets/{ref['repo_id']}/tree/{ref['revision']}"


def download(ref, name):
    from huggingface_hub import get_token, hf_hub_download

    if not re.fullmatch(r"[0-9a-f]{40}", ref["revision"] or ""):
        raise ValueError("Expected a pinned HF commit SHA")
    return Path(hf_hub_download(repo_id=ref["repo_id"], repo_type="dataset",
                                revision=ref["revision"], filename=name, token=get_token()))


def fetch_index(ref, local_dataset=None):
    from .evidence import digest, read

    path = local_dataset / "results.json" if local_dataset else download(ref, "results.json")
    sha = digest(path)
    if ref.get("sha256", sha) != sha:
        raise ValueError("HF results.json SHA-256 mismatch")
    index = read(path)
    if index["schema_version"] != 2:
        raise ValueError("Unsupported results.json version")
    return index["websites"], sha


def candidates(sites, pins):
    tags = [row["image"]["value"] for row in sites.values()]
    missing = sorted(set(tags) - pins.keys())
    if missing:
        raise ValueError(f"Missing candidate digests for {', '.join(missing)}")
    return {tag: pins[tag] for tag in tags}


def archives(sites):
    for site, row in sites.items():
        for group in row["groups"]:
            archive = group["archive"]
            yield f"{site}/{archive['file']}", archive


def check_remote(info, sites):
    files = {item.rfilename: item for item in info.siblings}
    for path, archive in archives(sites):
        item = files.get(path)
        if item is None or item.size not in (None, archive["bytes"]):
            raise ValueError(f"Missing or incomplete HF archive: {path}")
        if getattr(item, "lfs", None) and item.lfs.sha256 != archive["sha256"]:
            raise ValueError(f"HF archive SHA-256 mismatch: {path}")


def check_upload(api, ref, operations):
    """Compare the pinned Hub metadata with the files passed to create_commit."""
    from huggingface_hub.utils.sha import git_hash
    from .evidence import digest

    repo, revision = ref["repo_id"], ref["revision"]
    info = api.dataset_info(repo, revision=revision, files_metadata=True)
    if info.sha != revision:
        raise ValueError("HF returned a different commit")
    files = {item.rfilename: item for item in info.siblings}
    for op in operations:
        name = op.path_in_repo
        item = files.get(name)
        if item is None or item.size not in (None, op.upload_info.size):
            raise ValueError(f"Missing or incomplete HF file: {name}")
        if item.lfs and item.lfs.sha256:
            match = item.lfs.sha256 == op.upload_info.sha256.hex()
        elif not item.lfs and item.blob_id:
            # A regular Git blob uses Git's content ID. An LFS blob is just a pointer.
            match = item.blob_id == git_hash(Path(op.path_or_fileobj).read_bytes())
        else:
            emit("progress", phase="missing_remote_digest", file=name)
            path = api.hf_hub_download(repo, name, repo_type="dataset", revision=revision)
            match = digest(Path(path)) == op.upload_info.sha256.hex()
        if not match:
            raise ValueError(f"HF checksum mismatch: {name}")


def pr_metadata(args, props):
    owner, name = args.dataset.split("/")
    for key in ("model", "harness"):
        provided = getattr(args, key)
        if provided and props[key] and provided != props[key]:
            raise ValueError(f"--{key} conflicts with the evaluation")
        props[key] = props[key] or provided
        if not props[key]:
            raise ValueError(f"Imported candidate has no {key}. Supply --{key}.")
    return {"schema_version": 1, "name": args.name or name, "organization": args.organization or owner, **props}


def write_pr(stage, metadata, pins, ref):
    from .evidence import encode

    (stage / "images.json").write_bytes(encode(pins))
    (stage / "submission.json").write_bytes(encode({**metadata, "evidence": {**ref, "url": dataset_url(ref)}}))
    # Allow collaborators to traverse the PR directory when both files are group-readable.
    if all((stage / name).stat().st_mode & 0o040 for name in ("images.json", "submission.json")):
        stage.chmod(stage.stat().st_mode | (stage.parent.stat().st_mode & 0o050))


def prepare(args):
    from huggingface_hub import HfApi
    from .evidence import destination

    info = HfApi().dataset_info(args.dataset, revision=args.revision, files_metadata=True)
    ref = {"repo_id": args.dataset, "revision": info.sha}
    sites, checksum = fetch_index(ref)
    ref["sha256"] = checksum
    props = properties(sites)
    check_remote(info, sites)
    with destination(args.out) as stage:
        write_pr(stage, pr_metadata(args, props), candidates(sites, images.read_pins(args.images)), ref)
    return summary(args.out, sites, ref)


def push(args, *, revision=None, on_commit=None):
    from huggingface_hub import CommitOperationAdd, HfApi, get_token
    from huggingface_hub.utils import validate_repo_id
    from .evidence import destination, read

    if bool(args.images) != bool(args.out):
        raise ValueError("Use --images and --out together to prepare a PR")
    validate_repo_id(args.dataset)
    if "/" not in args.dataset:
        raise ValueError("Specify the HF dataset as OWNER/REPO")
    if not get_token():
        raise ValueError("Sign in to Hugging Face first with 'hf auth login'")
    directory = args.directory.resolve()

    def source(name):
        path = directory / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Expected a regular export file: {name}")
        return path

    index = source("results.json")
    data = read(index)
    if data["schema_version"] != 2:
        raise ValueError("Expected a v2 dataset from submission export")
    sites = data["websites"]
    props = properties(sites)
    if args.out:
        metadata = pr_metadata(args, props)
        pins = candidates(sites, images.read_pins(args.images))

    # Explicit operations keep unrelated files and directories out of the commit.
    with destination(args.out) if args.out else nullcontext() as stage:
        operations = [CommitOperationAdd(path_in_repo=name, path_or_fileobj=source(name))
                      for name in ("results.json", "README.md")]
        expected = dict(archives(sites))
        for name in terminal.track(list(expected)):
            emit("progress", phase="check_archive", file=name)
            op = CommitOperationAdd(path_in_repo=name, path_or_fileobj=source(name))
            if (op.upload_info.size != expected[name]["bytes"]
                    or op.upload_info.sha256.hex() != expected[name]["sha256"]):
                raise ValueError(f"Local archive size or SHA-256 mismatch: {name}")
            operations.append(op)

        api = HfApi(token=True)
        if not revision:
            terminal.stage(f"Publishing {args.dataset}")
            emit("progress", phase="upload", dataset=args.dataset, files=len(operations))
            api.create_repo(args.dataset, repo_type="dataset", private=True, exist_ok=True)
            commit = api.create_commit(repo_id=args.dataset, repo_type="dataset", operations=operations,
                                       commit_message="Publish webProgramBench judge evidence")
            revision = commit.oid
            if on_commit:
                on_commit(revision)
        ref = {"repo_id": args.dataset, "revision": revision, "sha256": operations[0].upload_info.sha256.hex()}
        terminal.stage("Checking published evidence")
        emit("progress", phase="check_upload", revision=revision)
        check_upload(api, ref, operations)
        if stage:
            write_pr(stage, metadata, pins, ref)
    return summary(args.out or directory, sites, {**ref, "url": dataset_url(ref)})


def submission_index(args, local_dataset=None):
    from .evidence import read
    if args.action == "restore" and not (args.directory / "submission.json").exists():
        index = read(args.directory / "results.json")
        if index["schema_version"] != 2:
            raise ValueError("Expected a restorable v2 dataset")
        properties(index["websites"])
        return index["websites"], None

    metadata = read(args.directory / "submission.json")
    ref = metadata["evidence"]
    if metadata["schema_version"] != 1 or not ref["sha256"]:
        raise ValueError("Invalid submission version or missing index checksum")
    if ref["url"] != dataset_url(ref):
        raise ValueError("Dataset link disagrees with the pinned HF revision")
    sites, _ = fetch_index(ref, local_dataset)
    for key, recorded in properties(sites).items():
        if not metadata[key] or (recorded and metadata[key] != recorded):
            raise ValueError(f"Submission {key} disagrees with evidence")
    pins = images.read_pins(args.directory / "images.json")
    if candidates(sites, pins) != pins:
        raise ValueError("Unexpected candidate images")
    return sites, ref


def recover(args, *, local_dataset=None):
    from wcs_judge_scoring.lib_evaluation import aggregate_node_entries
    from .evidence import destination, segment
    from .snapshot import bundle, restore_group

    sites, ref = submission_index(args, local_dataset)
    if ref is None:
        local_dataset = args.directory
    restore = args.action == "restore"
    with destination(args.out) if restore else nullcontext() as stage:
        for site, row in sites.items():
            entries = []
            groups = {g["role"]: g for g in row["groups"]}
            with bundle(site, row) as packages:
                for role in terminal.track(list(groups)):
                    emit("progress", phase=args.action, website=site, group=role)
                    group = groups[role]
                    name = f"{site}/{group['archive']['file']}"
                    archive = local_dataset / name if local_dataset else download(ref, name)
                    # Verification only needs one restored experiment at a time.
                    with nullcontext(stage) if restore else TemporaryDirectory() as work:
                        target = Path(work) / site / segment(group["directory"])
                        target.mkdir(parents=True)
                        entries.extend(restore_group(archive, group, row["image"]["image_id"],
                                                     packages[group["identity"]], target))
            if aggregate_node_entries(entries) != row["score"]:
                raise ValueError(f"{site}: aggregate score mismatch")
    return summary(args.out if restore else args.directory, sites, ref)


def execute(args):
    from httpx import HTTPError
    from zstandard import ZstdError

    try:
        if args.action == "publish":
            from .wizard import publish
            return publish(args)
        actions = {"export": export, "push": push, "prepare": prepare, "verify": recover, "restore": recover}
        return actions[args.action](args)
    except (OSError, DockerException, ValueError, KeyError, TypeError, AttributeError, EOFError, tarfile.TarError,
            ZstdError, HTTPError) as exc:
        raise SettingsError(f"Submission {args.action} failed: {exc}") from exc
