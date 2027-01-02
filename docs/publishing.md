# Submit candidate images and evaluation results

> [!IMPORTANT]
> **Before opening a submission PR, make every submitted candidate image and the Hugging Face dataset repository public.** Anyone must be able to pull the images and download the evaluation files without signing in or requesting access. Keep both public after submission.

This guide is optional. To run everything on one machine, use [environment setup](environment.md), [inference](inference.md) and [evaluation](evaluation.md). You can evaluate a local candidate without uploading it.

Run these commands from the webProgramBench checkout root. To submit [completed evaluations](evaluation.md#read-the-report), use three destinations.

| Destination | What belongs there |
| --- | --- |
| Container registry | Candidate images containing the implementations |
| Hugging Face dataset | Judge trajectories, logs, screenshots and scores |
| [Submissions PR](https://github.com/NJUNLP/webProgramBench-submissions) | Only `images.json` with registry digests and `submission.json` with the pinned dataset link and model information |

For one submission, use one candidate model, one Harness, one judge model and at most one evaluation per website. Keep the original evaluation files until verification finishes. You sign in to Hugging Face and open the pull request yourself.

## Submit all 20 websites for one model

Run the wizard in an interactive terminal at the repository root on the machine with your evaluation workspace, candidate images and matching judge-bundles. **One wizard publishes both the candidate images and the judge results.** Select the 20 evaluations once. Baseboard finds the exact image for each site and builds the digest manifest for your single pull request.

### 1. Sign in once

Use accounts with write access to the container registry and the Hugging Face dataset namespace. If you use another registry, replace `ghcr.io` with its host. An exported `HF_TOKEN` takes precedence over your [saved HF login](https://huggingface.co/docs/huggingface_hub/en/quick-start).

```bash
docker login ghcr.io
uv run --extra task hf auth login
```

**Check what you will share before confirming.** Inspect image layers, settings, logs and screenshots. The export preserves runtime configuration, including experiment database passwords and Mailu secrets. Use isolated test credentials. Revoke exposed credentials and prepare a safe run if needed. New HF datasets are private. Existing public datasets and public image repositories publish uploads immediately.

### 2. Publish the images and judge results together

```bash
uv run --extra task wcs-baseboard submission publish
```

1. **Select the candidate model.** The count shows coverage of the websites in this checkout. For a complete submission, look for **20/20**.
2. **Select the configuration** if prompted. The wizard separates Harnesses, judge models and combinations of endpoint, database and live reference inputs. It marks unavailable input metadata as unknown. For imported images, check the displayed tags, keep only matching candidates and supply any missing model and Harness names.
3. **Review the sites.** The wizard selects all eligible sites in the release catalog with the most recently updated complete report for each. Extra sites start unchecked. The timestamp comes from the top-level `result.json` file. Press **↑/↓** to move, **Space** to toggle a site, **A** to toggle all, and **→** to choose an earlier evaluation. Press **Enter** to continue. Review the final selection after changing configurations.
4. **Confirm the destinations.** Use a writable registry namespace such as `ghcr.io/your-org`, your HF username or organization, and a unique submission name such as `my-model-v1`. The registry field uses `WCS_IMAGE_REGISTRY` when configured. Otherwise it suggests your Docker login for GHCR when available. Enter your GitHub organization here if publishing for a team. The HF namespace defaults to your HF account independently. Edit any default before pressing **Enter**. The last field is the full path for the two PR files. Use a new or empty directory, optionally inside your cloned fork.
5. **Review the scores, image IDs and destinations.** For 20 sites, expect 20 candidate images under `ghcr.io/your-org/wcs/infer-result` and one HF dataset. At **[Y/n]**, press **Enter** to approve both uploads. Type **n** and press **Enter**, or press **Ctrl+C**, to cancel.

The wizard scans local workbench reports, checks the recorded image IDs against Docker and excludes reference runs, incomplete evaluations, removed groups and partial bundles. If a site is missing, check the local candidate tag, matching judge-bundle and group files. A completed zero score counts. For a 20-site submission, check that **20 sites** remain selected in the final preview.

Baseboard recomputes the scores, checks each local tag against the evaluated image ID, pushes the images and records their registry digests in `images.json`. It uploads the evidence with the Hugging Face SDK and checks the pinned commit's file sizes and digests against the original export. For large files it compares SHA-256. For ordinary Git files it compares Git blob IDs. It fetches an individual file only if HF omits its digest. The wizard restores and scores the local archives against your judge-bundles. The separate `submission verify` command still reads the pinned dataset for independent review.

The PR directory contains both files once verification succeeds. When both JSON files are group-readable, the directory inherits group read and traversal permissions from its parent. Local image tags stay intact.

**Interrupted upload?** Run the same `submission publish` command and select **Resume**. The selection and staged evidence stay under `workspace/.submissions/` until success. Keep that directory private. Baseboard reuses a finished export, checks saved image digests and reuses the HF commit once recorded. It removes the temporary publication directory on success. The original experiments stay untouched.

### 3. Make the images and dataset public

The wizard verifies uploads using your credentials. **You must check public access separately.** Review the contents for secrets before changing visibility.

- **Container registry** — Set each package containing submitted images to **Public**. From a Docker client signed out of the registry, pull each image by the digest recorded in `images.json`.
- **Hugging Face** — The wizard creates new datasets as private. Set the dataset repository to **Public** and disable gated access. In a signed-out browser, open the revision linked in `submission.json` and confirm you can download `results.json` and a group archive.

### 4. Open one pull request

Fork [NJUNLP/webProgramBench-submissions](https://github.com/NJUNLP/webProgramBench-submissions). Copy the generated directory into your fork if the wizard did not already write it there. For the example above, your PR should add exactly these files.

```text
submissions/your-org/my-model-v1/
├── images.json
└── submission.json
```

Open a pull request from your fork on GitHub. Keep the HF commit and image digests available. Never commit the evidence archives, workspace, login tokens or HF cache.

## What the wizard uploads

Each candidate keeps its local tag. For example, Baseboard publishes `wcs/infer-result/ckan/infer_example:latest` as `ghcr.io/your-org/wcs/infer-result:ckan-infer_example`. The PR references the registry digest so reviewers can retrieve the evaluated version even if the tag changes.

The v2 dataset has a README, `results.json` and one `<website>/group-N.tar.zst` per group. Each archive stores a file map in `tree.json` and one object per distinct SHA-256 within the group. It covers the judge experiment's attempts, including failed retries, and available command logs for the scoring branch. The published package and checklist come from the matching judge-bundle during recovery. The archive references these files by hash, including copies under `output/workspace`.

Export creates a single dataset. It includes the judge's database and Mailu configuration, per-node OpenCode settings and executor prompts. It skips Python bytecode caches, lock files and runner home data outside `workspace/evaluations/`.
