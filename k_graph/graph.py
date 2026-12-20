"""Build a LlamaIndex property graph from repository files."""

import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote, unquote

from llama_index.core.graph_stores import SimplePropertyGraphStore
from llama_index.core.graph_stores.types import EntityNode, Relation
from tree_sitter_language_pack import get_parser

LANGUAGES = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "tsx", ".cs": "csharp",
    ".gd": "gdscript", ".java": "java", ".go": "go", ".rs": "rust",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml",
}
DOCUMENTS = {".md", ".markdown", ".txt", ".rst"}
DATA = {".json", ".yaml", ".yml", ".csv", ".toml"}
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build"}
DECLARATIONS = {
    "function_definition", "class_definition", "function_declaration",
    "method_definition", "method_declaration", "class_declaration",
    "interface_declaration", "struct_item", "enum_item", "function_item",
    "type_declaration", "struct_specifier", "function_declarator",
    "pair", "block_mapping_pair",
}
COMMON_TERMS = {
    "data", "file", "graph", "name", "path", "runs", "steps", "text",
    "type", "uses", "value", "with",
}


def repository_files(root):
    """Respect Git's ignore rules when available, otherwise walk the directory."""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True, check=False,
        )
    except FileNotFoundError:
        result = None
    if result is not None and result.returncode == 0:
        paths = (root / os.fsdecode(name) for name in result.stdout.split(b"\0") if name)
    else:
        paths = (
            Path(directory) / name
            for directory, dirs, names in os.walk(root, followlinks=False)
            for _ in [dirs.__setitem__(slice(None), [d for d in dirs if d not in SKIP_DIRS])]
            for name in names
        )
    return sorted(
        path for path in paths
        if not any(part in SKIP_DIRS for part in path.relative_to(root).parts)
        and not path.is_symlink() and path.is_file() and path.resolve().is_relative_to(root)
    )


def sections(text):
    lines = text.splitlines()
    start = 0
    title = "Introduction"
    for index, line in enumerate(lines):
        match = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if match:
            if index > start:
                yield title, start + 1, index, "\n".join(lines[start:index])
            title, start = match.group(1), index
    if start < len(lines):
        yield title, start + 1, len(lines), "\n".join(lines[start:])


def symbols(text, language):
    parser = get_parser(language)
    source = text.encode("utf-8")
    root = parser.parse(source).root_node
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type not in DECLARATIONS:
            continue
        name = node.child_by_field_name("name") or node.child_by_field_name("key")
        if name is None:
            continue
        value = source[name.start_byte:name.end_byte].decode("utf-8").strip("\"'")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", value):
            yield value, node.start_point.row + 1, node.end_point.row + 1


def match_term(name, text):
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name).replace("_", " ").replace("-", " ").split()
    if not parts or sum(map(len, parts)) < 4 or " ".join(parts).lower() in COMMON_TERMS:
        return None
    pattern = r"(?<!\w)" + r"[\s_-]*".join(map(re.escape, parts)) + r"(?!\w)"
    return re.search(pattern, text, re.IGNORECASE)


def build_graph(root, output=None):
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Not a directory: {root}")
    output = Path(output).resolve() if output else None
    store = SimplePropertyGraphStore()
    nodes, relations, documents, targets = [], [], [], []

    def add_node(id_, kind, path, start, end, **extra):
        nodes.append(EntityNode(name=id_, label=kind, properties={
            "path": path, "start_line": start, "end_line": end, **extra,
        }))

    def add_edge(source, target, label, **evidence):
        relations.append(Relation(source_id=source, target_id=target, label=label, properties=evidence))

    for path in repository_files(root):
        if path.resolve() == output or path.suffix.lower() not in DOCUMENTS | DATA | LANGUAGES.keys():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if "\0" in text:
            continue
        relative = path.relative_to(root).as_posix()
        identifier = quote(relative, safe="/")
        suffix = path.suffix.lower()
        file_id = f"file:{identifier}"
        line_count = len(text.splitlines())
        add_node(file_id, "file", relative, 1 if line_count else 0, line_count)
        if suffix in DOCUMENTS:
            for title, start, end, content in sections(text):
                section_id = f"section:{identifier}:{start}"
                add_node(section_id, "section", relative, start, end, title=title, text=content)
                add_edge(file_id, section_id, "contains")
                documents.append((section_id, relative, start, content))
        else:
            targets.append((file_id, relative, 1, path.stem))
            language = LANGUAGES.get(suffix)
            if language:
                for name, start, end in symbols(text, language):
                    symbol_id = f"symbol:{identifier}:{start}:{name}"
                    add_node(symbol_id, "data_key" if suffix in DATA else "symbol",
                             relative, start, end, name=name)
                    add_edge(file_id, symbol_id, "contains")
                    targets.append((symbol_id, relative, start, name))

    for section_id, doc_path, start, content in documents:
        for target_id, target_path, target_line, name in targets:
            match = match_term(name, content)
            if match:
                line = start + content[:match.start()].count("\n")
                add_edge(section_id, target_id, "mentions", path=doc_path, line=line,
                         text=match.group(), target_path=target_path, target_line=target_line)
        for match in re.finditer(r"\]\(([^)#]+)(?:#[^)]*)?\)", content):
            link = unquote(match.group(1).split("?", 1)[0])
            if "://" in link or link.startswith("/"):
                continue
            resolved = (root / doc_path).parent.joinpath(link).resolve()
            if not resolved.is_relative_to(root):
                continue
            target_id = f"file:{quote(resolved.relative_to(root).as_posix(), safe='/')}"
            if any(node.id == target_id for node in nodes):
                add_edge(section_id, target_id, "links_to", path=doc_path,
                         line=start + content[:match.start()].count("\n"), text=match.group())
    store.upsert_nodes(nodes)
    store.upsert_relations(relations)
    return store
