# 3. Evaluate results

Complete [environment preparation](environment.md) first. Use a local image from [inference](inference.md) or [pull a candidate by digest](environment.md#pull-the-release-images). An imported candidate uses the receiving host’s website definition, sandbox and URL blacklist. Its original inference directory is optional. You can evaluate the reference website on its own by using the same judge runner and publication selection.

A **judge runner image** contains the trusted evaluator and the published testsuite packages for one website. Use [Baseboard](environment.md#pull-the-release-images) to pull it on the Docker Engine used by the Dashboard and worker. Its local image reference follows `wcs/judge-bundle/<website>/<timestamp>:latest`. For example, `wcs/judge-bundle/ckan/20261222-110033-091093:latest` is a CKAN runner. Use the timestamp and image ID of the release you received. The workbench uses the image's publication index to list packages and versions.

## Submit in the Dashboard

1. In **Tasks → Create Task**, create `ckan-judge` with type **Parallel evaluation** and open its **Evaluation workspace**.
2. Select **New evaluations**. Choose the CKAN **Judge runner image**. In the left column, select one publication version per experiment group. The newest version is selected by default for each group. Keep the complete set for a whole-website score, or select one group to check your setup.
3. In the right column, select one or more **Inference result images**. To run the same packages on a fresh original CKAN deployment, enable **Also evaluate the reference website**. You can enable that option by itself.
4. Choose an **Execution model** from the shared model catalog, such as `deepseek-direct`. This model executes the tests. Use the same execution model and package versions when comparing candidates.
5. Review the selections and submit. Open an evaluation's details to see per-group progress and provisional scores. Use **View evaluation workflow** to inspect workflow stages and logs, and **Download evaluation report** for the final result.

### How capacity works

The evaluation limit is measured in concurrent environments per Task and defaults to 60. Set **Concurrent environments** in the evaluation workspace before submitting a large batch. Each candidate image and the reference are separate targets. A target reserves one environment for every selected group at once and holds the full reservation until its retained groups finish.

With ten packages, three candidate images and the reference require up to 40 environments. If the limit is 49 and all 40 are reserved, a new target that needs ten groups waits for capacity. If a single target needs more than the limit, increase the limit or submit a smaller selection. Lowering the limit leaves active evaluations running. Prefect enforces reservations for Dashboard and CLI submissions.

## Submit with the CLI

Run the following from the checkout root. Reuse your existing Task if it was created in the Dashboard. Inspect the actual image references first.

```bash
uv run --extra task wcs-task init workspace/tasks/ckan-judge --kind judge

docker image ls --filter 'reference=wcs/judge-bundle/ckan/*:latest' \
  --format '{{.Repository}}:{{.Tag}}  {{.ID}}'
docker image ls --filter 'reference=wcs/infer-result/ckan/*:*' \
  --format '{{.Repository}}:{{.Tag}}  {{.ID}}'
```

Set `RUNNER_IMAGE` and `CANDIDATE_IMAGE` to the actual image references. Omit `CANDIDATE_IMAGE` when evaluating only the reference. The script reads the same runner index as the Dashboard, chooses the newest publication per group, and writes separate request files for the candidate and reference workflows.

```bash
export RUNNER_IMAGE='wcs/judge-bundle/ckan/20261222-110033-091093:latest'
# Use the first released candidate, or substitute your own local tag.
export CANDIDATE_IMAGE="$(python3.12 -c 'import json; print(next(iter(json.load(open("images/infer/ckan.json")))))')"

uv run --extra task python - <<'PY'
import json
import os
from pathlib import Path
import subprocess

from wcs_cli import load_settings
from workflows.judge.inputs import publication_choices, runner_bundle

runner_image = os.environ["RUNNER_IMAGE"]
runner_image_id = subprocess.check_output(
    ["docker", "image", "inspect", "--format", "{{.Id}}", runner_image],
    text=True,
).strip()
_, records = runner_bundle(load_settings(Path.cwd()), runner_image, runner_image_id)
selected = [group["versions"][0] for group in publication_choices(records)]
if not selected:
    raise SystemExit("The selected runner has no published packages.")

request = {
    "runner_image": runner_image,
    "runner_image_id": runner_image_id,
    "publications": [
        {"package": row["package"], "identity": row["identity"]}
        for row in selected
    ],
    "options": {"execution": {"model": "deepseek-direct"}},
}
task = Path("workspace/tasks/ckan-judge")
(task / "reference-params.json").write_text(json.dumps(request, indent=2) + "\n")
if candidate_image := os.environ.get("CANDIDATE_IMAGE"):
    candidate_request = {**request, "image": candidate_image}
    (task / "candidate-params.json").write_text(json.dumps(candidate_request, indent=2) + "\n")

for row in selected:
    print(row["published_at"], row["package"], row["identity"])
PY
```

Review the selected packages before submitting. A package is identified by its relative path within the runner and its publication identity. To use a historical version, take both values from the same entry in the runner index. Submit one candidate workflow per image you want to compare. For a reference run, submit the second command with the same selected packages.

```bash
uv run --extra task wcs-task workflow run workflows/tasks/multi-judge.py:run \
  workspace/tasks/ckan-judge --params workspace/tasks/ckan-judge/candidate-params.json -d

uv run --extra task wcs-task workflow run workflows/tasks/multi-judge.py:reference \
  workspace/tasks/ckan-judge --params workspace/tasks/ckan-judge/reference-params.json -d
```

Monitor each workflow with the ID returned at submission.

```bash
uv run --extra task wcs-exp workflow status EVALUATION_RUN_ID
uv run --extra task wcs-exp workflow events EVALUATION_RUN_ID --follow
```

## What happens during evaluation

- The workflow records the runner image ID, the selected publication identities, and the candidate image if present. Each group gets its own evaluation environment.
- The runner copies its selected publication from `/opt/wcs/judge-bundle` into that attempt's `/workspace/evaluations/<attempt-id>/package`. It verifies the copy, then deletes the staged bundle directory from its own container. The candidate and reference paths both run the selected package's `Redistributable/execute.py`.
- For a candidate, the workflow restores the committed image and gives it a fresh PostgreSQL database. It starts the app through `/workspace/start.sh`. The evaluator reaches the candidate at `http://website.test:18000`. If the launcher exits and both the in-container and evaluator-side probes fail, the result records a startup failure and scores zero for that group.
- For a reference evaluation, the workflow starts the original website from empty runtime volumes and runs the same testsuite on `http://website.test`. Test data and mail are isolated per group.
- A Harness interruption or incomplete execution triggers a retry of the affected group in a reinitialized environment. A completed test with failed assertions contributes its actual score. Once the group writes a completed score to `result.json`, the cleanup workflow reads it from the run directory. If cleanup is interrupted, the next attempt reuses that score and finishes releasing resources without repeating the tests. The final report is produced after the retained groups finish.

## Read the report

The plan and aggregate result are in `workspace/tasks/ckan-judge/output/evaluations/<run-id>/plan.json` and `result.json`. The report links each group's result and execution evidence, including per-node results and screenshots where captured. Within each group's experiment, check `workspace/evaluations/<attempt-id>/output/score.json` for the detailed scores.

The headline pass rate is **fully passing eligible nodes divided by all eligible nodes**. Eligibility comes from the published reference checklist. A node qualifies if the reference passed every applicable check across UI, network, and database. Setup nodes are included when eligible. A node that appears in several groups counts once per group execution. Missing, skipped, and errored eligible nodes stay in the denominator. Login preparation itself is outside the assertion score.

The report also records the average reward across eligible nodes and the UI, network, and database assertion rewards. Each layer uses its expected checks as the denominator. A skipped or omitted step cannot increase the score. Read the whole-website result from the sum of the eligible nodes across groups. The UI may show a provisional score while a group is running. Compare final scores on the same runner, package selection, and execution model.

## Troubleshoot and clean up

| What you see | What to check |
| --- | --- |
| No judge runner images | Check the worker and Dashboard Docker Engine, the local `wcs/judge-bundle/<website>/<timestamp>:latest` reference, and the image's `io.webclonesuite.judge-bundle.publications` label. |
| A candidate is missing from the list | Check the worker's Docker Engine for `wcs/infer-result/<website>/<experiment>:<tag>`. The website must match the selected runner. |
| A target stays queued | Compare its group count with the Task's concurrency limit and current reservations, then check that the Prefect worker is online. |
| A group repeats | Open its workflow logs and look for startup errors, an interrupted test Harness, or invalid execution evidence. Check the API and container health before submitting more work. |
| Every group fails on its first Agent request | Check the Agent logs for HTTP errors. If both the host and runner get the same 502 response, check the model gateway before retrying. |
| A candidate receives zero for startup | Check its launcher and the failed probes in the group's report. Confirm the candidate starts against a fresh database and listens on port `18000`. |

To share a scored run, [run the submission wizard](publishing.md#submit-all-20-websites-for-one-model) before deleting groups. **Delete groups** stops selected active groups and removes their environments, records, and evaluation files. This changes the scope of the evaluation. To run a comparison again, submit another evaluation with the original selection. When cancelling an evaluation, the workflow releases its running group environments. Results already on disk can be inspected before explicit deletion.
