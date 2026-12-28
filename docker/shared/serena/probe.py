"""Warm Serena's real language server and symbol cache while building an image."""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from serena.config.serena_config import SerenaConfig
from serena.project import Project


async def probe(root, relative_path, symbol):
    config = SerenaConfig.from_config_file().with_headless_mode_overrides()
    project = Project.load(str(root), serena_config=config)
    manager = project.create_language_server_manager()
    files = project.gather_source_files()
    try:
        for filename in files:
            manager.get_language_server(filename).request_document_symbols(filename)
        manager.save_all_caches()
    finally:
        manager.stop_all()
    server = StdioServerParameters(
        command="/opt/serena/bin/serena",
        args=[
            "start-mcp-server",
            "--transport",
            "stdio",
            "--project",
            str(root),
            "--context",
            "ide",
        ],
        env=dict(os.environ),
    )
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "find_symbol",
                {
                    "relative_path": relative_path,
                    "name_path_pattern": symbol,
                    "include_body": True,
                },
            )
            if result.isError or not any(
                symbol.split("/")[-1] in item.text
                for item in result.content
                if item.type == "text"
            ):
                raise RuntimeError(result.model_dump_json())
    data_folder = Path(config.get_project_serena_folder(root))
    receipt = {
        "project_root": str(root),
        "data_folder": str(data_folder),
        "indexed_files": len(files),
        "symbol": symbol,
        "source_sha256": hashlib.sha256(
            (root / relative_path).read_bytes()
        ).hexdigest(),
        "cache_files": [
            str(p.relative_to(data_folder))
            for p in data_folder.rglob("*")
            if p.is_file()
        ],
    }
    if not files or not any("cache" in item for item in receipt["cache_files"]):
        raise RuntimeError("Serena did not produce a source index")
    Path("/opt/wcs/serena-probe.json").write_text(json.dumps(receipt, indent=2))
    print(json.dumps(receipt, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=Path)
    parser.add_argument("relative_path")
    parser.add_argument("symbol")
    args = parser.parse_args()
    asyncio.run(probe(args.project, args.relative_path, args.symbol))
