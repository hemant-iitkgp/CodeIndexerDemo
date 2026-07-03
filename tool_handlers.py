from mcp import types
import code_indexer_handlers as handlers

TOOL_MAP = {
    "index_repository": handlers.handle_index_repository,
    "search_code":       handlers.handle_search_code,
    "get_chunk":         handlers.handle_get_chunk,
    "read_code":         handlers.handle_read_code,
    "get_index_status":  handlers.handle_get_index_status,
}


async def handle_tool_call(name: str, arguments: dict) -> list[types.TextContent]:
    handler = TOOL_MAP.get(name)
    if handler is None:
        text = f'{{"status":"error","message":"Unknown tool: {name}"}}'
    else:
        text = await handler(arguments)
    return [types.TextContent(type="text", text=text)]
