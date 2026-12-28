# 2. Run inference

Complete [environment preparation](environment.md) first. This guide runs one model against CKAN and produces a candidate image for [evaluation](evaluation.md). A batch can run several models, Harnesses, or repetitions. A **Harness** runs the model's tool calls and records its session. Each trial gets its own sandbox.

## Choose what the agent receives

The workflow uses the selected website's `docker/websites/<website>/task/README.md` as the task prompt and copies any companion files from the same directory. It also supplies the benchmark system instructions and the site's initial account information where available. The agent writes its implementation in `/workspace` inside the sandbox. Its deliverable includes `/workspace/start.sh`, which must initialize the app against the supplied PostgreSQL service and serve it on `0.0.0.0:18000`.

Keep all three input switches enabled to run the standard configuration. For an ablation, record exactly which switches you turn off.

| Setting | Effect when enabled |
| --- | --- |
| **Provide endpoints** | Supplies `endpoints.json` with the required HTTP endpoints and includes the corresponding instructions. |
| **Provide database contracts** | Supplies `database_schema.json` with database requirements and includes the corresponding instructions. |
| **Provide live reference** | Keeps the reference website at `http://website.test` available during inference and includes the instructions for exploring it. When disabled, the workflow stops the reference after the input export and before the agent starts. |

Each switch controls the corresponding instructions as well as the input. The website task and the agent's PostgreSQL service remain available in all three ablations. URLs such as `website.test` and `mail.test` resolve inside the assigned experiment. Use the experiment's desktop from the Dashboard if you need to inspect the reference interactively.

## Submit in the Dashboard

1. Open **Tasks → Create Task**. Name it `ckan-infer` and set **Task type** to **Parallel inference**. Open its **Inference console**.
2. Select **New batch** and choose the CKAN inference definition. In the left pane, create a model combination preset with `deepseek-think` and set **Runs** to 1. Use **Save and enable**, or enable an existing preset. The site definitions are in `experiments/infer/<website>/infer.yaml`.
3. In the right pane, select **mini-swe-agent** for that enabled preset. The `hivekit` catalog also includes **OpenCode** and **Pi**. To compare Harnesses, enable the preset for each Harness you want to run.
4. Review the three **Inference inputs** switches. The default **Time limit per run** is 6 hours, and the default **Automatic retry limit** is 10. Review the run count and submit the batch.
5. Use **Concurrent environments** on the console to set the in-flight limit for this Task. Start with one for a first run. This setting can change while work is queued or running. It applies across batches in the Task.

Open a trial to see environment preparation, inference, artifact saving, and release. In **Logs**, **Preview inference logs** shows individual Harness calls. Use **Show earlier log output** to reach the beginning of a long call. **View workflow** opens the underlying run and its stage logs.

## Submit with the CLI

Run these commands from the checkout root. Reuse the Task if you already created it in the Dashboard.

```bash
uv run --extra task wcs-task init workspace/tasks/ckan-infer --kind inference

cat > workspace/tasks/ckan-infer/params.json <<'JSON'
{
  "recipe": "experiments/infer/ckan/infer.yaml",
  "name": "ckan-first-run",
  "combinations": [
    {"model": "deepseek-think", "harness": "mini-swe-agent", "repetitions": 1}
  ],
  "timeout_seconds": 21600,
  "max_retries": 10,
  "include_endpoints": true,
  "include_database_contracts": true,
  "include_live_reference": true
}
JSON

uv run --extra task wcs-task workflow run workflows/tasks/multi-infer.py:run \
  workspace/tasks/ckan-infer --params workspace/tasks/ckan-infer/params.json -d
```

Replace the model short name with one in `experiments/models.yaml`. The Harness identifiers are `mini-swe-agent`, `opencode`, and `pi`. Add combinations or increase `repetitions` to create more independent trials. The three `include_*` fields default to `true`.

The detached command prints a run ID. Use that ID to check the batch. Use the individual trial run ID when you need the events for just one experiment. To explicitly cancel a run, use `uv run --extra task wcs-exp workflow cancel RUN_ID`.

```bash
uv run --extra task wcs-exp workflow status INFERENCE_RUN_ID
uv run --extra task wcs-exp workflow events INFERENCE_RUN_ID --follow
```

The Task uses a Prefect work queue to limit concurrent trials. The default is 50 in this checkout. Use the console's capacity setting if you want to change it while the Task is active. Closing the console or ending the CLI event stream leaves submitted work running.

## Recover interrupted runs

The workflow can resume a recoverable Harness interruption in the same experiment using its saved checkpoint. The wall-clock budget stays tied to the original run. When a run times out, is cancelled, or exhausts its retry limit, inspect the logs before deciding what to do with the remaining environment.

| Dashboard action | Use it when |
| --- | --- |
| **Continue retrying** | You want to continue the existing session and the workflow offers the action. It uses the original experiment and the remaining time. |
| **Reset and rerun** | You want a fresh environment and checkpoint using the original batch configuration. Earlier logs and committed images are retained. |
| **Commit image manually** | You have inspected the current implementation and want to evaluate it even though the Harness did not finish normally. A successful manual commit saves the image and releases the environment. |
| **Delete** | You want to remove cancelled records, logs, and uncommitted environments. Committed images and their source experiment records are retained. |

## Find the image and trajectory

Normal completion saves the candidate image and available trajectory, then releases the runtime. **Completed** means the Harness delivered an implementation. The evaluation determines its score.

```bash
docker image ls --filter 'reference=wcs/infer-result/ckan/*:*' \
  --format '{{.Repository}}:{{.Tag}}  {{.ID}}'
```

Record the complete image reference, including its tag. The repository name follows `wcs/infer-result/<website>/<experiment-directory-name>`.

| What to inspect | Where to find it |
| --- | --- |
| Batch inputs, trials, and outcome | `workspace/tasks/ckan-infer/output/inferences/<batch-id>/plan.json` and `result.json` |
| Run outcome and exported trajectory | In the inference experiment directory, `artifacts/inference/result.json` and `artifacts/inference/trajectory/` |
| Live HiveKit logs | In the experiment directory, `logs/hivekit/`, which backs the container's `/logs` mount |
| Candidate image provenance | In the experiment directory, `artifacts/containers/sandbox/agent/commit.json`, with the Docker reference and image ID |

For mini-swe-agent, the workflow adds available Chrome and Mailu instructions. Models whose catalog metadata explicitly excludes image input have `read_image` disabled. To investigate whether an image reached a supported model, inspect the tool result and the next request in the trajectory. A screenshot file alone records that the browser saved an image.

Keep the experiment directory for logs and provenance. To submit your candidate for evaluation on another machine, [publish the image and send the digest JSON](publishing.md#submit-a-candidate). The receiving worker does not need your inference workspace.
