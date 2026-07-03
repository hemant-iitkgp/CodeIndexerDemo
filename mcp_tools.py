from mcp import types


def get_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="index_repository",
            description=(
                "Index a repository for code search. Run this before any search. "
                "Subsequent calls on the same repo perform an incremental update."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": "Absolute path to the repository root.",
                    },
                    "force": {
                        "type": "boolean",
                        "description": "If true, force a full re-index even if already indexed.",
                        "default": False,
                    },
                },
                "required": ["repo_path"],
            },
        ),
        types.Tool(
            name="search_code",
            description=(
                "Semantic code search. Returns a ranked list of code unit pointers "
                "(qualified names + locations). Use get_chunk to fetch the actual code."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": "Absolute path to the indexed repository.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Natural language or code description of what to find.",
                    },
                    "k": {
                        "type": "integer",
                        "description": "Number of results to return (default 5).",
                        "default": 5,
                    },
                },
                "required": ["repo_path", "query"],
            },
        ),
        types.Tool(
            name="get_chunk",
            description=(
                "Fetch the code and graph neighbors for a specific code unit by its "
                "qualified name. Returns code text, location, and one-hop neighbor pointers."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": "Absolute path to the indexed repository.",
                    },
                    "qualified_name": {
                        "type": "string",
                        "description": "Fully-qualified name, e.g. tinydb.table.Table.search",
                    },
                },
                "required": ["repo_path", "qualified_name"],
            },
        ),
        types.Tool(
            name="read_code",
            description=(
                "Read the source code of a specific code unit. Faster than get_chunk "
                "when you only need the code text, not graph neighbors."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": "Absolute path to the indexed repository.",
                    },
                    "qualified_name": {
                        "type": "string",
                        "description": "Fully-qualified name of the code unit.",
                    },
                },
                "required": ["repo_path", "qualified_name"],
            },
        ),
        types.Tool(
            name="get_index_status",
            description=(
                "Get the indexing status of a repository, or list all indexed repositories."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": "Absolute path to the repository. Omit to list all.",
                    },
                },
                "required": [],
            },
        ),
    ]
