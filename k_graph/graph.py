"""Build a LlamaIndex property graph from repository files."""

import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

import pathspec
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
# Artwork and other binary assets: file nodes only (no text is read), so documents can link to them.
ASSETS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".tga", ".tif", ".tiff", ".psd",
    ".pdf", ".ttf", ".otf", ".fbx", ".obj", ".blend", ".wav", ".mp3", ".ogg",
}
IGNORE_FILE = ".kgraphignore"
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build"}
DECLARATIONS = {
    "function_definition", "class_definition", "function_declaration",
    "method_definition", "method_declaration", "class_declaration",
    "interface_declaration", "struct_item", "enum_item", "function_item",
    "type_declaration", "struct_specifier", "function_declarator",
    "struct_declaration", "enum_declaration", "enum_member_declaration",
    "record_declaration", "delegate_declaration",
    "pair", "block_mapping_pair",
}
# Declaration node type -> the symbol's kind, recorded on symbol nodes for the ontology.
KINDS = {
    "class_definition": "class", "class_declaration": "class",
    "function_definition": "function", "function_declaration": "function",
    "function_item": "function", "function_declarator": "function",
    "method_definition": "method", "method_declaration": "method",
    "interface_declaration": "interface", "struct_item": "struct", "struct_specifier": "struct",
    "struct_declaration": "struct", "enum_item": "enum", "enum_declaration": "enum",
    "enum_member_declaration": "enum member", "record_declaration": "record",
    "delegate_declaration": "delegate", "type_declaration": "type",
    "pair": "key", "block_mapping_pair": "key",
}
# A function declared directly inside one of these is a method.
CONTAINERS = {"class", "struct", "interface", "record"}
COMMON_TERMS = {
    "data", "file", "graph", "name", "path", "runs", "steps", "text",
    "type", "uses", "value", "with",
}
# A term defined in more files than this (per target kind) is too ambiguous to link.
MAX_TARGET_FILES = 5
# Strongest first. "weak" (a lone prose word such as "first") is excluded unless requested.
MATCH_KINDS = ("qualified", "code", "identifier", "phrase", "weak")
STOPWORDS = {
    "a", "all", "an", "and", "as", "at", "be", "by", "for", "from", "if", "in", "into", "is",
    "it", "no", "not", "of", "off", "on", "or", "out", "the", "to", "up", "with",
}
WORD = re.compile(r"[^\W_]+")
SEPARATOR = re.compile(r"[\s_-]+")
QUALIFIED = re.compile(r"(?<![\w.])[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")
URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
LINK = re.compile(r"\]\(\s*<?((?P<path>[^)#>\s]*)(?:#[^)>\s]*)?)>?(?:\s+\"[^\"]*\")?\s*\)")


@dataclass
class Report:
    """What the generator skipped, so a reviewer can see coverage gaps."""

    ambiguous_terms: dict = field(default_factory=dict)  # term -> {kind: file count}
    receipt: dict = field(default_factory=dict)  # how the graph was built; see build_receipt


RECEIPT_VERSION = 1
MAX_RECEIPT_TERMS = 2000  # ambiguous terms kept in a receipt, the most widely defined first


def tool_version():
    try:
        return importlib.metadata.version("k-graph")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def text_fingerprint(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def asset_fingerprint(size):
    return f"size:{size}"


def combine_fingerprints(parts):
    """One digest for (repository-relative path, fingerprint) pairs, whatever their order."""
    digest = hashlib.sha1()
    for path, fingerprint in sorted(parts):
        digest.update(f"{path}\0{fingerprint}\n".encode("utf-8"))
    return digest.hexdigest()


def git_state(root, paths):
    """{"commit", "dirty"} for the repository at root, or None outside Git. dirty is True when a
    file among `paths` has uncommitted changes (so the graph file and notes do not count)."""
    def run(*args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False, timeout=30)

    try:
        head = run("rev-parse", "HEAD")
        status = run("status", "--porcelain=v1", "-z", "-uall")
    except (OSError, subprocess.SubprocessError):
        return None
    if head.returncode != 0 or status.returncode != 0:
        return None
    changed, entries = set(), iter(status.stdout.split(b"\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        changed.add(os.fsdecode(entry[3:]))
        if entry[:1] in b"RC":
            next(entries, None)  # a rename or copy is followed by its original path
    return {"commit": head.stdout.decode().strip(), "dirty": bool(changed & set(paths))}


def ignore_fingerprint(root, ignore_file=None):
    path = Path(ignore_file) if ignore_file else root / IGNORE_FILE
    try:
        return text_fingerprint(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def build_receipt(root, options, fingerprints, ambiguous):
    """A record of how a graph was built: tool, options, Git commit and a digest of the files it
    read. It holds no timestamp, so the same repository still gives the same bytes."""
    ranked = sorted(ambiguous.items(), key=lambda item: (-max(item[1].values()), item[0]))
    return {
        "version": RECEIPT_VERSION,
        "k_graph": tool_version(),
        "options": options,
        "git": git_state(root, [path for path, _ in fingerprints]),
        "files": len(fingerprints),
        "source_digest": combine_fingerprints(fingerprints),
        "ambiguous": {"total": len(ambiguous), "terms": dict(ranked[:MAX_RECEIPT_TERMS])},
    }


def scanned_fingerprints(root, options, output=None, ignore_file=None):
    """(path, fingerprint) for every file a build with these options reads, as it is now."""
    root = Path(root).resolve(strict=True)
    output = Path(output).resolve() if output else None
    found = []
    for path in repository_files(root, options["exclude"], options["include"],
                                 ignore_file or options.get("ignore_file")):
        suffix = path.suffix.lower()
        if path.resolve() == output or suffix not in DOCUMENTS | DATA | ASSETS | LANGUAGES.keys():
            continue
        relative = path.relative_to(root).as_posix()
        if suffix in ASSETS:
            found.append((relative, asset_fingerprint(path.stat().st_size)))
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if "\0" not in text:
            found.append((relative, text_fingerprint(text)))
    return found


def verify_receipt(receipt, root, output=None, ignore_file=None):
    """Problems found by rereading the files a graph was built from: [] if it still matches or
    has no receipt (an older graph). Catches files added, removed or edited since the build."""
    if not receipt:
        return []
    now = scanned_fingerprints(root, receipt["options"], output, ignore_file)
    if combine_fingerprints(now) == receipt["source_digest"]:
        return []
    return [f"the files changed since the graph was built ({receipt['files']} scanned then, {len(now)} now): "
            "rebuild it"]


def load_receipt(path):
    """The receipt stored in a graph file, or {} for a graph built without one."""
    return json.loads(Path(path).read_text(encoding="utf-8")).get("receipt") or {}


def is_word_char(char):
    return char.isalnum() or char == "_"


def ignore_spec(root, ignore_file=None):
    """Patterns from the ignore file (default: .kgraphignore at the root), in .gitignore syntax."""
    path = Path(ignore_file) if ignore_file else root / IGNORE_FILE
    if ignore_file is None and not path.is_file():
        return None
    return pathspec.GitIgnoreSpec.from_lines(path.read_text(encoding="utf-8").splitlines())


def repository_files(root, exclude=(), include=(), ignore_file=None):
    """Respect Git's ignore rules when available, otherwise walk the directory.

    Paths matched by the repository's .kgraphignore (or ignore_file) are skipped. include and
    exclude are regular expressions searched in each repository-relative POSIX path: with any
    include, a path must match one of them; a path matching any exclude is skipped.
    """
    include = [re.compile(pattern) for pattern in include]
    exclude = [re.compile(pattern) for pattern in exclude]
    ignored = ignore_spec(root, ignore_file)

    def wanted(relative):
        return (not include or any(pattern.search(relative) for pattern in include)) \
            and not any(pattern.search(relative) for pattern in exclude) \
            and not (ignored and ignored.match_file(relative))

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
        and wanted(path.relative_to(root).as_posix())
        and not path.is_symlink() and path.is_file() and path.resolve().is_relative_to(root)
    )


def sections(text):
    lines = text.splitlines()
    start = 0
    title = "Introduction"
    fence = None
    for index, line in enumerate(lines):
        marker = re.match(r"^\s*(```|~~~)", line)
        if marker:
            fence = None if fence == marker.group(1) else fence or marker.group(1)
            continue
        match = None if fence else re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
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
            # A node that ends at column 0 ends on the previous line (e.g. a trailing YAML block).
            end = node.end_point.row + (1 if node.end_point.column else 0)
            yield (value, node.start_point.row + 1, max(end, node.start_point.row + 1), node.start_byte,
                   node.end_byte, KINDS[node.type])


def term_key(name):
    """Normalize an identifier to (lowercase letters, word-boundary offsets), or None if too generic.

    ``roll_dice``, ``rollDice`` and ``roll-dice`` all become ("rolldice", {4}); in a document
    the words may be joined directly or separated by whitespace, ``_`` or ``-``.
    """
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name).replace("_", " ").replace("-", " ").split()
    if not parts or sum(map(len, parts)) < 4 or " ".join(parts).lower() in COMMON_TERMS:
        return None
    offsets, total = set(), 0
    for part in parts[:-1]:
        total += len(part)
        offsets.add(total)
    return "".join(parts).lower(), frozenset(offsets)


def code_spans(text):
    """Character ranges of inline code and fenced code blocks in Markdown-like text."""
    spans = [match.span() for match in re.finditer(r"`[^`\n]+`", text)]
    fence = None
    offset = 0
    for line in text.splitlines(keepends=True):
        marker = re.match(r"\s*(```|~~~)", line)
        if marker and fence is None:
            fence, begin = marker.group(1), offset
        elif marker and marker.group(1) == fence:
            spans.append((begin, offset + len(line)))
            fence = None
        offset += len(line)
    if fence is not None:
        spans.append((begin, offset))
    return spans


def match_kind(text, begin, end, boundaries, spans):
    """Classify a document match: code, identifier, phrase, or weak (a plain prose word)."""
    if any(start <= begin and end <= stop for start, stop in spans):
        return "code"
    matched = text[begin:end]
    if not any(char.isspace() for char in matched):
        own = term_key(matched)
        return "identifier" if boundaries and own and own[1] == boundaries else "weak"
    words = WORD.findall(matched.lower())
    return "weak" if STOPWORDS.intersection(words) else "phrase"


def hidden_spans(text):
    """Link destinations and URLs: a file name or anchor there is not a reference to a symbol."""
    return ([match.span(1) for match in LINK.finditer(text)]
            + [match.span() for match in URL.finditer(text)])


def find_qualified(text, members):
    """Yield (container, member, start, end) for each ``Container.Member`` reference in text."""
    hidden = hidden_spans(text)
    for match in QUALIFIED.finditer(text):
        if any(start <= match.start() < stop for start, stop in hidden):
            continue
        parts = match.group().split(".")
        offset = match.start()
        for container, member in zip(parts, parts[1:]):
            if (container, member) in members:
                begin = offset
                yield container, member, begin, begin + len(container) + 1 + len(member)
            offset += len(container) + 1


def find_terms(text, index, longest):
    """Yield (key, boundaries, start, end) for every occurrence of an indexed term in text.

    Link destinations and URLs are skipped: a file name or heading anchor in a link is not a
    reference to a symbol (local file links become ``links_to`` edges instead).
    """
    hidden = hidden_spans(text)
    words = [word for word in WORD.finditer(text)
             if not any(start <= word.start() < stop for start, stop in hidden)]
    for first, word in enumerate(words):
        if word.start() and is_word_char(text[word.start() - 1]):
            continue
        key, cuts = "", set()
        for last in range(first, len(words)):
            current = words[last]
            if last > first:
                if not SEPARATOR.fullmatch(text, words[last - 1].end(), current.start()):
                    break
                cuts.add(len(key))
            key += current.group().lower()
            if len(key) > longest:
                break
            end = current.end()
            if end < len(text) and is_word_char(text[end]):
                continue
            for boundaries in index.get(key, ()):
                if cuts <= boundaries:
                    yield key, boundaries, word.start(), end


def generate(root, output=None, exclude=(), max_target_files=MAX_TARGET_FILES, include_weak=False,
             include=(), ignore_file=None):
    """Return the graph store and a report of skipped ambiguous terms."""
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Not a directory: {root}")
    output = Path(output).resolve() if output else None
    store = SimplePropertyGraphStore()
    report = Report()
    nodes, relations, documents = {}, [], []
    fingerprints = []  # (path, fingerprint) of each file read, for the receipt
    # key -> boundaries -> kind -> path -> first (target id, line, name)
    targets = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
    # (container name, member name) -> path -> first (member id, line); exact case
    members = defaultdict(dict)

    def add_node(id_, label, path, start, end, category, **extra):
        nodes[id_] = EntityNode(name=id_, label=label, properties={
            "path": path, "start_line": start, "end_line": end, "category": category, **extra,
        })

    def add_edge(source, target, label, **evidence):
        relations.append(Relation(source_id=source, target_id=target, label=label, properties=evidence))

    def add_target(id_, kind, path, line, name):
        normalized = term_key(name)
        if normalized:
            targets[normalized[0]][normalized[1]][kind].setdefault(path, (id_, line, name))

    for path in repository_files(root, exclude, include, ignore_file):
        suffix = path.suffix.lower()
        if path.resolve() == output or suffix not in DOCUMENTS | DATA | ASSETS | LANGUAGES.keys():
            continue
        relative = path.relative_to(root).as_posix()
        if suffix in ASSETS:
            add_node(f"file:{quote(relative, safe='/')}", "asset", relative, 0, 0, "asset",
                     bytes=path.stat().st_size)
            fingerprints.append((relative, asset_fingerprint(path.stat().st_size)))
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if "\0" in text:
            continue
        fingerprints.append((relative, text_fingerprint(text)))
        identifier = quote(relative, safe="/")
        file_id = f"file:{identifier}"
        line_count = len(text.splitlines())
        category = "doc" if suffix in DOCUMENTS else "data" if suffix in DATA else "code"
        add_node(file_id, "document" if category == "doc" else "file", relative,
                 1 if line_count else 0, line_count, category)
        if suffix in DOCUMENTS:
            for title, start, end, content in sections(text):
                section_id = f"section:{identifier}:{start}"
                add_node(section_id, "section", relative, start, end, "doc", title=title, text=content)
                add_edge(file_id, section_id, "contains")
                documents.append((section_id, relative, start, content))
        else:
            add_target(file_id, "file", relative, 1, path.stem)
            language = LANGUAGES.get(suffix)
            if language:
                kind = "data_key" if suffix in DATA else "symbol"
                enclosing = []  # (name, end byte, kind) of declarations around the current one
                for name, start, end, start_byte, end_byte, declared in symbols(text, language):
                    symbol_id = f"symbol:{identifier}:{start}:{name}"
                    while enclosing and enclosing[-1][1] <= start_byte:
                        enclosing.pop()
                    if declared == "function" and enclosing and enclosing[-1][2] in CONTAINERS:
                        declared = "method"
                    add_node(symbol_id, kind, relative, start, end, category, name=name, kind=declared)
                    add_edge(file_id, symbol_id, "contains")
                    add_target(symbol_id, kind, relative, start, name)
                    for container in {path.stem, *(outer for outer, _, _ in enclosing)}:
                        members[container, name].setdefault(relative, (symbol_id, start))
                    enclosing.append((name, end_byte, declared))

    index = {}
    for key, by_boundaries in targets.items():
        for boundaries, by_kind in by_boundaries.items():
            for kind, by_path in list(by_kind.items()):
                if len(by_path) > max_target_files:
                    report.ambiguous_terms.setdefault(key, {})[kind] = len(by_path)
                    del by_kind[kind]
            if by_kind:
                index.setdefault(key, []).append(boundaries)
    longest = max(map(len, index), default=0)
    for pair, by_path in list(members.items()):
        if len(by_path) > max_target_files:
            del members[pair]

    for section_id, doc_path, start, content in documents:
        linked = set()
        for container, member, begin, end in find_qualified(content, members):
            for target_path, (target_id, target_line) in sorted(members[container, member].items()):
                if target_id not in linked:
                    linked.add(target_id)
                    add_edge(section_id, target_id, "mentions", path=doc_path,
                             line=start + content.count("\n", 0, begin), text=content[begin:end],
                             match="qualified", target_path=target_path, target_line=target_line)
        spans = code_spans(content)
        best = {}  # strongest, then earliest, occurrence of each term in the section
        for key, boundaries, begin, end in find_terms(content, index, longest):
            kind = match_kind(content, begin, end, boundaries, spans)
            rank = MATCH_KINDS.index(kind)
            if (kind != "weak" or include_weak) and rank < best.get((key, boundaries), (len(MATCH_KINDS),))[0]:
                best[key, boundaries] = rank, begin, end
        for (key, boundaries), (rank, begin, end) in sorted(best.items(), key=lambda item: item[1][1:]):
            line = start + content.count("\n", 0, begin)
            text = content[begin:end]
            for target_kind, by_path in sorted(targets[key][boundaries].items()):
                for target_path, (target_id, target_line, name) in sorted(by_path.items()):
                    kind = MATCH_KINDS[rank]
                    # A one-word name in code (`Fire`) must match case exactly; `plan` is not Plan().
                    if kind == "code" and not boundaries and text != name:
                        kind = "weak"
                    if (kind != "weak" or include_weak) and target_id not in linked:
                        linked.add(target_id)
                        add_edge(section_id, target_id, "mentions", path=doc_path, line=line, text=text,
                                 match=kind, target_path=target_path, target_line=target_line)
        for match in LINK.finditer(content):
            link = unquote(match.group("path").split("?", 1)[0])
            if not link:
                continue
            if "://" in link or link.startswith(("/", "mailto:")):
                continue
            resolved = (root / doc_path).parent.joinpath(link).resolve()
            if not resolved.is_relative_to(root):
                continue
            target_id = f"file:{quote(resolved.relative_to(root).as_posix(), safe='/')}"
            if target_id in nodes:
                add_edge(section_id, target_id, "links_to", path=doc_path,
                         line=start + content.count("\n", 0, match.start()), text=match.group())
    store.upsert_nodes(list(nodes.values()))
    store.upsert_relations(relations)
    options = {"include": list(include), "exclude": list(exclude),
               "ignore_file": str(ignore_file) if ignore_file else None,
               "ignore_sha": ignore_fingerprint(root, ignore_file),
               "max_target_files": max_target_files, "include_weak": include_weak}
    report.receipt = build_receipt(root, options, fingerprints, report.ambiguous_terms)
    return store, report


def save(store, output, receipt=None):
    """Write a graph as sorted JSON with LF line endings, so the same repository gives identical bytes.
    A receipt (Report.receipt) is stored with it under "receipt"."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(store.graph.model_dump_json())
    data["triplets"].sort()
    if receipt:
        data["receipt"] = receipt
    output.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def build_graph(root, output=None, exclude=(), max_target_files=MAX_TARGET_FILES, include_weak=False,
                include=(), ignore_file=None):
    return generate(root, output, exclude, max_target_files, include_weak, include, ignore_file)[0]


def verify_graph(store, root):
    """Check every node and edge against the files under root; return a list of problems."""
    root = Path(root).resolve(strict=True)
    cache = {}
    problems = []

    def lines_of(path):
        if path not in cache:
            file = root / path
            try:
                inside = file.resolve().is_relative_to(root) and file.is_file()
                cache[path] = file.read_text(encoding="utf-8").splitlines() if inside else None
            except (UnicodeDecodeError, OSError):
                cache[path] = None
        return cache[path]

    def text_at(path, line, text):
        lines = lines_of(path)
        if lines is None or not 1 <= line <= len(lines):
            return False
        return text in "\n".join(lines[line - 1:line + text.count("\n")])

    nodes = store.graph.nodes
    by_path = defaultdict(list)
    for node in nodes.values():
        by_path[node.properties["path"]].append(node)
    for node in nodes.values():
        props = node.properties
        if node.label == "asset":
            file = root / props["path"]
            if not (file.resolve().is_relative_to(root) and file.is_file()):
                problems.append(f"{node.id}: file {props['path']} is missing")
            continue
        lines = lines_of(props["path"])
        if lines is None:
            problems.append(f"{node.id}: file {props['path']} is missing or unreadable")
            continue
        start, end = props["start_line"], props["end_line"]
        if node.label in {"file", "document"}:
            if (start, end) != ((1 if lines else 0), len(lines)):
                problems.append(f"{node.id}: line range {start}-{end} != file length {len(lines)}")
        elif not 1 <= start <= end <= len(lines):
            problems.append(f"{node.id}: line range {start}-{end} is outside {props['path']}")
        elif node.label == "section" and props["text"] != "\n".join(lines[start - 1:end]):
            problems.append(f"{node.id}: section text changed")
        elif "name" in props and props["name"] not in "\n".join(lines[start - 1:end]):
            problems.append(f"{node.id}: {props['name']!r} not found at lines {start}-{end}")
    for _, edge, _ in store.graph.get_triplets():
        if edge.source_id not in nodes or edge.target_id not in nodes:
            problems.append(f"{edge.source_id} -{edge.label}-> {edge.target_id}: dangling edge")
            continue
        evidence = edge.properties
        name = f"{edge.source_id} -{edge.label}-> {edge.target_id}"
        if edge.label in {"mentions", "links_to"}:
            if not text_at(evidence["path"], evidence["line"], evidence["text"]):
                problems.append(f"{name}: {evidence['text']!r} not at {evidence['path']}:{evidence['line']}")
            if evidence["path"] != nodes[edge.source_id].properties["path"]:
                problems.append(f"{name}: evidence path differs from source section")
        if edge.label == "mentions":
            target = nodes[edge.target_id].properties
            if (evidence["target_path"], evidence["target_line"]) != (target["path"], target["start_line"]):
                problems.append(f"{name}: target evidence differs from target node")
            target_name = target.get("name", PurePosixPath(target["path"]).stem)
            if evidence.get("match") == "qualified":
                container, _, member = evidence["text"].rpartition(".")
                inside = container == PurePosixPath(target["path"]).stem or any(
                    other.properties.get("name") == container
                    and other.properties["start_line"] <= target["start_line"] <= other.properties["end_line"]
                    for other in by_path.get(target["path"], ()) if other.id != edge.target_id)
                if member != target_name or not inside:
                    problems.append(f"{name}: {evidence['text']!r} does not name the target")
            else:
                expected = term_key(target_name)
                if expected is None or "".join(WORD.findall(evidence["text"])).lower() != expected[0]:
                    problems.append(f"{name}: {evidence['text']!r} does not name the target")
    return problems
