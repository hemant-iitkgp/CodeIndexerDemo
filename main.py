import os
import sys
import asyncio
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp_tools import get_tools
from tool_handlers import handle_tool_call
import code_indexer_handlers

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)

app = Server("code-indexer")
code_indexer_handlers._data_dir = DATA_DIR


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return get_tools()


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    return await handle_tool_call(name, arguments)


async def _warmup():
    # Give the MCP handshake one event-loop tick to complete, then pre-load
    # the SentenceTransformer model in a thread so the first tool call is fast.
    await asyncio.sleep(0.5)
    try:
        await asyncio.to_thread(code_indexer_handlers._get_manager)
    except Exception:
        pass  # warm-up failure is non-fatal; first tool call will retry


async def main():
    async with stdio_server() as (read_stream, write_stream):
        asyncio.create_task(_warmup())
        await app.run(
            read_stream,
            write_stream,
            app.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(main())
