"""The memory over MCP, as Claude Desktop, Claude Code or Cursor use it. Needs: pip install -e ".[mcp]"."""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client


async def talk(folder: Path) -> None:
    base = ["-m", "second_memory", "--db", str(folder / "memory.db"), "--key-file", str(folder / "key")]
    server = StdioServerParameters(command=sys.executable, args=[*base, "mcp"], env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        print("Tools:", ", ".join(sorted(t.name for t in (await session.list_tools()).tools)))
        await session.call_tool("remember", {"text": "The user likes short answers.", "origin": "agent"})
        found = await session.call_tool("recall", {"query": "how should answers be"})
        print("Found:", "short answers" in found.content[0].text)
        # An assistant's own note is never enough to act on.
        found = await session.call_tool("recall", {"query": "how should answers be", "purpose": "action"})
        print("Found for an action:", "short answers" in found.content[0].text)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(talk(Path(folder)))
