# 1. Prepare the environment

This guide starts with a Linux host that already has Docker Engine, Docker Compose v2, and Python 3.12. It uses CKAN to demonstrate the full workflow. Complete these steps once before running [inference](inference.md) or [evaluation](evaluation.md).

WCS uses a **Task** to organize runs and their outputs. A **workflow** describes the steps of a run. An **experiment** is an isolated Docker environment that a workflow creates for an inference run or evaluation group. Prefect records and schedules workflow runs. A worker on the Docker host executes them. The Dashboard and CLI submit work to the same backend.

## Check out the release and install WCS

Use the same Linux account to check out the repository, prepare images, and run WCS. Use an x86-64 Docker host for the supplied runner and browser binaries. You also need Git and [uv](https://docs.astral.sh/uv/). Building the Dashboard requires Node.js 24.15 or later in the 24.x series and npm. The CLI route can skip the Dashboard build.

Run the following commands from the checkout root after cloning. Use the prebuilt reference images in the release catalogs for all 20 websites. The examples use CKAN. Record the Git revision with your results.

```bash
git clone https://github.com/NJUNLP/webProgramBench.git
cd webProgramBench
git rev-parse HEAD

docker info --format 'Engine={{.ServerVersion}}  Data root={{.DockerRootDir}}'
docker compose version
docker context show
python3.12 --version
uv sync --locked --python 3.12 --extra task
mkdir -p workspace
```

The account must be able to access the Docker Engine without changing users. Use the same Engine for Baseboard, the worker, and the Dashboard. Keep the original checkout permissions so services such as CoreDNS (UID/GID `65532:65532`) can read their bind-mounted configuration files. WCS writes local state, experiment configurations, and results under `workspace/`. Put the checkout and Docker data root on storage with space for reference images, candidate images, and result files.

## Configure the workspace and models

Create `.env` at the repository root with your editor. On an existing workspace, merge the settings you need and retain the resource ledger, state path, and network allocation settings used by its experiments. Substitute real API base URLs and credentials. Percent-encode reserved URI characters in database passwords.

```dotenv
WCS_RESOURCE_STATE_DIR=./workspace/state
WCS_RESOURCE_DATABASE_URL=postgresql://wcs_resource:REPLACE_RESOURCE_PASSWORD@127.0.0.1:55432/wcs_resource
WCS_RESOURCE_IPV4_POOLS=10.240.0.0/16
WCS_RESOURCE_HOST_PORT_RANGES=30000-39999
WCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28

PREFECT_HOME=./workspace/prefect
PREFECT_SERVER_API_HOST=127.0.0.1
PREFECT_SERVER_API_PORT=4200
PREFECT_API_URL=http://127.0.0.1:4200/api
WCS_PREFECT_WORK_POOL=wcs-local
PREFECT_SERVER_DATABASE_CONNECTION_URL=postgresql+asyncpg://prefect:REPLACE_PREFECT_PASSWORD@127.0.0.1:55432/prefect

INFER_API_BASE_URL=https://inference.example/v1
INFER_API_KEY=REPLACE_INFERENCE_KEY
JUDGE_API_BASE_URL=https://evaluation.example/v1
JUDGE_API_KEY=REPLACE_EVALUATION_KEY
```

Choose address and port pools that stay clear of the host's routes, VPN, other Docker networks, and occupied ports. WCS allocates experiment addresses and ports from these pools. WCS processes that manage the same Docker Engine should share its resource ledger and state directory.

On a shared Docker host, choose a subnet pool and port range that do not overlap other deployments. Separate WCS ledgers cannot see each other’s reservations. Stopped containers can leave networks allocated. Check existing subnets with `docker network ls -q | xargs -r docker network inspect --format '{{.Name}} {{json .IPAM.Config}}'` before the first run.

Keep API credentials in `.env`. For a single operator, run `chmod 600 .env`. Edit [the model catalog](../experiments/models.yaml) to register models for both roles. For the CKAN example you can replace the catalog with the following minimal configuration. Alternatively, update the two existing entries and their provider environment variable names. Each short name should occur once. Use the exact model IDs served by your provider and the matching OpenRouter metadata slugs.

```yaml
providers:
  inference_gateway:
    base_url_env: INFER_API_BASE_URL
    api_key_env: INFER_API_KEY
    api: chat
    models:
      deepseek-think:
        modelID: REPLACE_INFERENCE_PROVIDER_MODEL_ID
        metadata_model: REPLACE_INFERENCE_OPENROUTER_SLUG
  evaluation_gateway:
    base_url_env: JUDGE_API_BASE_URL
    api_key_env: JUDGE_API_KEY
    api: chat
    models:
      deepseek-direct:
        modelID: REPLACE_EVALUATION_PROVIDER_MODEL_ID
        metadata_model: REPLACE_EVALUATION_OPENROUTER_SLUG
```

The short name is what you select in WCS. `modelID` is the identifier sent to your provider. `metadata_model` is the OpenRouter catalog identifier used to load model capabilities. The worker must reach the OpenRouter model catalog, and the experiment must reach the configured API gateway. This example uses Chat Completions. For providers that use `responses` or `anthropic`, use the protocol supported by both the provider and the selected Harness. Supply API-specific generation settings, such as `max_tokens` for Anthropic, in the model configuration. Inference and evaluation may share a provider or use separate ones.

Where a proxy is required, configure registry access on the Docker daemon and dependency downloads on the BuildKit builder. `WCS_PROXY_URL` configures the runtime proxy for WCS components that use it. A proxy address used by a container must be reachable from that container.

## Start PostgreSQL

Prefect stores workflow history in its database. WCS stores Docker resource allocations in a separate database. Both can share one local PostgreSQL instance with separate logins. The website and candidate still get their own databases inside their experiments.

After saving `.env`, run the following commands. Baseboard can pull `postgres:17-bookworm` on the first start.

```bash
uv run --extra task wcs-baseboard postgres start
uv run --extra task wcs-baseboard postgres status
```

Baseboard reads the two connection URLs in `.env`. It starts the local container on their loopback address and port, creates the databases and login roles with the specified passwords, and enables `pg_trgm` in the Prefect database. The local URLs use the same address and port. The default container is `wcs-control-postgres`. Run the same command to reuse its data volume. If you change the database passwords in `.env`, rerun `start` to apply them and reload the connection settings in the services that use them. To set the connection limit when creating a container for concurrent evaluations, add `--max-connections 200` to `start`.

For a PostgreSQL server you already manage outside Baseboard, prepare the two databases and their logins on that server, enable `pg_trgm` in the Prefect database, and put the actual URLs in `.env`.

The proxy CA and key under `docker/shared/sandbox/defaults/` are public bootstrap files. The inference workflow generates a new CA inside each fresh sandbox. Never install the bootstrap CA in the host trust store.

## Prepare the Docker images

In an interactive terminal, Baseboard shows the number of completed images, the current image and Docker layer progress. Cached images are marked `Cached`. PostgreSQL commands show the current operation. For plain output, use `-o human`. Use `-o json` for the final result or `-o event` for a stream of events. Specifying any output format or redirecting stdout disables the live display.

### Pull the release images

Run this from the checkout root using the same Docker Engine and account as the worker. The current GHCR packages require read access. If needed, run `docker login ghcr.io` with your GitHub username and a token with package read access. Baseboard uses Docker's existing credentials.

```bash
uv run --extra task wcs-baseboard image pull
```

With no selectors or manifest files, this command reads every `*.json` recursively under [images/](../images/). It pulls the runtime images for all 20 websites, their judge runners, 100 candidate implementations, HiveKit and the shared services. The catalogs include database, cache and other service images, so no separate pulls are needed. To try just the CKAN example, [pull a subset](#pull-a-subset) instead.

Baseboard pulls up to 16 images at a time. To change the limit for one run, use `uv run --extra task wcs-baseboard image pull --parallel 4`. Use `--parallel 1` for serial downloads. Each terminal row shows the most recently active layer of one image. If a pull fails, the remaining downloads continue and Baseboard lists the failures at the end.

Baseboard pulls by digest and restores the local names used by the workflows. It reuses cached images and Docker reuses shared layers. Running the command again picks up missing images. Official catalogs can update existing tags. Keep only trusted release catalogs under `images/`.

Verify the local tags before starting a batch.

```bash
docker image inspect wcs/website-ckan:0.1.0 wcs/coredns:0.1.0 wcs/vnc:0.1.0 \
  hivekit-agent-minisweagent:0.1.0-integration.12 \
  hivekit-postgres:16.15-integration.0 hivekit-proxy:0.1.0-integration.0 \
  --format '{{.Id}} {{json .RepoTags}}'
docker image ls --filter 'reference=wcs/judge-bundle/ckan/*:latest'
docker image ls --filter 'reference=wcs/infer-result/ckan/*:*'
```

Continue to [Start the server and worker](#start-the-server-and-worker).

### Pull a subset

Each selector names a JSON file without its extension or a directory relative to `images/`. For example, `judge/ckan` selects `images/judge/ckan.json` and `judge` selects the whole directory. Use the first command to run inference and evaluate your own CKAN implementation. The second adds the released candidates.

```bash
uv run --extra task wcs-baseboard image pull shared hivekit website/ckan judge/ckan
uv run --extra task wcs-baseboard image pull infer/ckan
```

For a candidate supplied by another team, follow [Receive a submission](publishing.md#receive-a-submission). With `-f`, Baseboard loads only the listed files and any selectors you explicitly include. Use `-f images.yaml` for a legacy YAML manifest.

### Kolibri offline channels

The repository includes [three offline channel drives](../docker/websites/kolibri/src/test_channels/README.md). Compose mounts them read-only from the checkout at `/media/wcs-drive-1`, `/media/wcs-drive-2` and `/media/wcs-drive-3`. A regular clone includes all three drives. No separate download is required.

## Start the server and worker

After PostgreSQL is ready, start Prefect from the repository root. WCS reads `WCS_PREFECT_WORK_POOL` from `.env`, creates the process pool if needed, and starts a local Worker after the API is ready. Both processes keep running in the background.

```bash
uv run --extra task wcs-exp prefect server start -d
uv run --extra task wcs-exp prefect server status
```

Check that `api_healthy` is true, `database.backend` is `postgresql`, and `worker.process_state` is `running`. If submissions stay queued, check the pool name, API URL, and `PREFECT_HOME/worker.log`. The managed Worker uses this checkout and the issuing account's Docker access. If it exits, rerun the same start command. WCS reuses the running Server and starts a replacement Worker. If you manage workers separately, add `--server-only` to the start command.

## Start the Dashboard if you are using it

If you are human, start with the Dashboard instructions. If you are an AI, use either route. Both routes run the same workflows.

```bash
node --version
npm --prefix packages/wcs-dashboard/web ci
npm --prefix packages/wcs-dashboard/web run build
uv run --extra task wcs-dashboard serve
```

Open [the Dashboard](http://127.0.0.1:2332). For a remote host, keep the loopback binding and forward the port from your local machine with `ssh -N -L 2332:127.0.0.1:2332 user@docker-host`. The Dashboard can submit Docker operations using the host account's permissions. Keep it behind a trusted access path.

Continue to [Run inference](inference.md) to create a candidate. Go to [Evaluate results](evaluation.md) if your candidate image is available on this Docker Engine, or if you want to evaluate only the reference website.

## Stop the control services

Run `uv run --extra task wcs-dashboard down` to stop the Dashboard. Workflows can continue while the Dashboard is offline. To shut down the full stack, let active workflows finish, then run `uv run --extra task wcs-exp prefect server stop`. This stops the managed Worker before shutting down the Server. If no other clients use the local PostgreSQL instance, stop it with `uv run --extra task wcs-baseboard postgres stop`. This preserves the database volume and workspace files.
