"""Test transport injection around the production flow; no production mock flag."""

from pathlib import Path
from unittest.mock import patch

from prefect import flow
from prefect.flows import load_flow_from_entrypoint

REPO = Path(__file__).resolve().parents[4]


@flow(persist_result=False)
def configure_fixture(directory: str, service: str):
    configure = load_flow_from_entrypoint(str(REPO / "workflows/llm/ground.py") + ":configure")
    metadata = configure.fn.__globals__["openrouter"]
    url = (Path(directory) / "logs/catalog-url.txt").read_text().strip()
    with patch.object(metadata, "MODELS_URL", url):
        return configure(directory=directory, service=service)
