"""
Central language registry for code-indexer.

Every stage (discovery, extractor, graph_builder, chunker) imports from here
instead of duplicating parser initialisation or module-naming logic.
"""

import os
from tree_sitter import Language, Parser

# Maps file extension (lowercase) → language identifier
EXTENSION_TO_LANG: dict[str, str] = {
    ".py":   "python",
    ".java": "java",
    ".cpp":  "cpp",
    ".cc":   "cpp",
    ".cxx":  "cpp",
    ".h":    "cpp",
    ".hpp":  "cpp",
    ".hxx":  "cpp",
    ".json": "json",
}

# Module-level cache: lang → Parser instance (lazy, created on first use)
_parsers: dict[str, Parser] = {}


def lang_for_file(path: str) -> str | None:
    """Return the language identifier for a file path, or None if unsupported."""
    _, ext = os.path.splitext(path)
    return EXTENSION_TO_LANG.get(ext.lower())


def get_parser(lang: str) -> Parser:
    """
    Return the tree-sitter Parser for the given language.
    Parsers are lazily initialised and cached for the process lifetime.

    Raises ImportError if the required tree-sitter grammar package is not installed.
    Raises ValueError for unknown language identifiers.
    """
    if lang in _parsers:
        return _parsers[lang]

    if lang == "python":
        import tree_sitter_python as tspython
        parser = Parser(Language(tspython.language()))

    elif lang == "java":
        try:
            import tree_sitter_java as tsjava
        except ImportError:
            raise ImportError(
                "tree-sitter-java is not installed. "
                "Run: pip install tree-sitter-java"
            )
        parser = Parser(Language(tsjava.language()))

    elif lang == "cpp":
        try:
            import tree_sitter_cpp as tscpp
        except ImportError:
            raise ImportError(
                "tree-sitter-cpp is not installed. "
                "Run: pip install tree-sitter-cpp"
            )
        parser = Parser(Language(tscpp.language()))

    elif lang == "json":
        try:
            import tree_sitter_json as tsjson
        except ImportError:
            raise ImportError(
                "tree-sitter-json is not installed. "
                "Run: pip install tree-sitter-json"
            )
        parser = Parser(Language(tsjson.language()))

    else:
        raise ValueError(f"No tree-sitter parser available for language: {lang!r}")

    _parsers[lang] = parser
    return parser


def file_to_module(
    file_rel: str,
    lang: str,
    package_hint: str | None = None,
) -> str:
    """
    Derive the canonical module/namespace identifier for a source file.

    python : src/utils/helpers.py       -> src.utils.helpers
    java   : com/example/util/Foo.java  -> com.example.util.Foo
             (uses package_hint from the AST package declaration when available;
              falls back to path-based naming)
    cpp    : src/utils/helpers.cpp      -> src::utils::helpers
    json   : config/settings.json       -> config.settings

    file_rel must use forward slashes (normalise with replace(os.sep, '/') first).
    """
    norm = file_rel.replace("\\", "/")

    if lang == "python":
        if norm.endswith("/__init__.py"):
            return norm[: -len("/__init__.py")].replace("/", ".")
        if norm.endswith("/__init__"):
            return norm[: -len("/__init__")].replace("/", ".")
        if norm.endswith(".py"):
            return norm[:-3].replace("/", ".")
        return norm.replace("/", ".")

    elif lang == "java":
        # Module = PACKAGE (parent dir), not file path, to avoid QN collision with top-level class.
        if package_hint:
            return package_hint  # e.g. "com.example.util"
        # Fallback: derive package from parent directory
        if norm.endswith(".java"):
            norm = norm[:-5]
        if "/" in norm:
            return norm.rsplit("/", 1)[0].replace("/", ".")
        return "default"

    elif lang == "cpp":
        for ext in (".cpp", ".cc", ".cxx", ".h", ".hpp", ".hxx"):
            if norm.endswith(ext):
                norm = norm[: -len(ext)]
                break
        return norm.replace("/", "::")

    elif lang == "json":
        if norm.endswith(".json"):
            norm = norm[:-5]
        return norm.replace("/", ".")

    # Generic fallback
    return norm.replace("/", ".")
