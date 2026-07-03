import tree_sitter
import tree_sitter_python
import chromadb
import sentence_transformers
import mcp

from tree_sitter import Language, Parser
import tree_sitter_python as tspython

PY_LANGUAGE = Language(tspython.language())
parser = Parser(PY_LANGUAGE)
code = b"def hello(): pass"
tree = parser.parse(code)
assert tree.root_node.type == "module"

print("All imports OK")
print(f"  chromadb:    {chromadb.__version__}")
print(f"  sentence-transformers: {sentence_transformers.__version__}")
import importlib.metadata
print(f"  mcp: {importlib.metadata.version('mcp')}")
