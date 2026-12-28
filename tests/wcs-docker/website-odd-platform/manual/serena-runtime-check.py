"""Query the running Serena MCP server for both probe symbols."""

import asyncio
import json
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

PROBES = [
    {
        "language": "java",
        "relative_path": "odd-platform-api/src/main/java/org/opendatadiscovery/oddplatform/service/AlertServiceImpl.java",
        "symbol": "AlertServiceImpl",
    },
    {
        "language": "typescript",
        "relative_path": "odd-platform-ui/src/lib/hooks/useAppDateTime.ts",
        "symbol": "useAppDateTime",
    },
]


async def main():
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            for probe in PROBES:
                result = await client.call_tool(
                    "find_symbol",
                    {
                        "relative_path": probe["relative_path"],
                        "name_path_pattern": probe["symbol"],
                        "include_body": True,
                    },
                )
                assert not result.isError, result
                matches = [
                    item
                    for content in result.content
                    if content.type == "text"
                    for item in json.loads(content.text)
                ]
                assert matches, (probe, result)
                source = (Path("/source") / probe["relative_path"]).read_text()
                for match in matches:
                    assert match["body"].strip() in source, probe["relative_path"]
                print(f"{probe['language']}: {probe['symbol']} -> {len(matches)} match(es), body verified")


if __name__ == "__main__":
    asyncio.run(main())
