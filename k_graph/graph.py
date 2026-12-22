"""Build a LlamaIndex property graph from repository files."""

import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
from collections import Counter, defaultdict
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
# A declaration of one of these kinds is a concept of the code, always a node, which its file
# implements. Any other (a method, a function, an enum member) is a node only if a document refers
# to it; otherwise it is listed in `members` of the type around it, or of its file.
CONCEPTS = CONTAINERS | {"enum", "delegate", "type"}
STRUCTURE = ("contains", "implements")  # edges that say where a node is, not what refers to it
CONCEPT_MIN = 3  # data files or records that share a value before the value is a concept of its own
CONCEPT_VALUE = re.compile(r"[^\W\d_](?:[^\W\d_]|[' _-]){2,39}")  # a word or a few, with no digits: a category, not an amount or an ID
NOT_CONCEPTS = {"true", "false", "null", "none", "yes", "no"}
CONCEPT_USES = 3  # times a section uses a concept's word, outside its heading, before the word alone links them
MEMBERS_MAX = 1000  # characters of a node's member list
# Parse-tree node types of JSON and YAML. A data record is a named object that is an element of
# an array (one card of a deck, one step of a workflow): what the file describes many of.
ARRAYS = {"array", "block_sequence", "flow_sequence"}
OBJECTS = {"object", "block_mapping", "flow_mapping"}
PAIRS = {"pair", "block_mapping_pair", "flow_pair"}
WRAPPERS = {"block_sequence_item", "block_node", "flow_node"}  # YAML puts values inside these
SCALARS = {"string", "number", "true", "false", "null", "plain_scalar", "single_quote_scalar", "double_quote_scalar"}
# An element of an array is a record, a thing of its own, only when the data names it with one of
# these (a card's "name"). An unnamed one (a level's stats, a perk, a room) is part of its file.
NAME_KEYS = ("name", "title", "label")
NAME_MAX = 80
FACT_VALUE = 40  # a longer value is prose, not a category
FACT_VALUES = 8  # distinct values kept for one key of a record
FACTS_MAX = 600  # characters of a record's facts
# Numbering in front of a heading says where the section is, not what it is about: "13.3 Lost
# actions", "4. Scenario setup", "Step 2 — Determining initiative", "Appendix E: Treasure index".
# An ID that the text is known by ("D-112: ...", "Scenario 14: ...") is not numbering and stays,
# and so does a count ("3 ways to win").
NUMBERING = re.compile(
    r"^\s*(?P<number>\d+(?:\.\d+)+\.?|\d+[.)]|(?:Step|Stage|Chapter|Part|Section|Appendix)\s+(?:\d+[a-z]?|[A-Z])\s*[.:—–-])"
    r"\s+(?=\S)", re.IGNORECASE)
COMMON_TERMS = {
    "data", "file", "graph", "name", "path", "runs", "steps", "text",
    "type", "uses", "value", "with",
}
# A term defined in more files than this (per target kind) is too ambiguous to link.
MAX_TARGET_FILES = 5
# Strongest first. "weak" (a lone prose word such as "first") is excluded unless requested.
MATCH_KINDS = ("qualified", "code", "identifier", "phrase", "weak")
WORD_MATCH = "word"  # a plain prose word that names a concept (a value data shares): linked, unlike other weak matches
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
    """A document's sections as (heading, start line, end line, text, level): level is the number
    of #s of the heading (0 for the text before the first heading)."""
    lines = text.splitlines()
    start, level = 0, 0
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
                yield title, start + 1, index, "\n".join(lines[start:index]), level
            title, start, level = match.group(1), index, len(line) - len(line.lstrip("#"))
    if start < len(lines):
        yield title, start + 1, len(lines), "\n".join(lines[start:]), level


def concept_title(heading):
    """A heading as (title, number): the title without numbering in front of it, and that numbering
    ("" for none). ("13.3 Lost actions" gives ("Lost actions", "13.3").) A heading that is only a
    number is left as it is."""
    match = NUMBERING.match(heading)
    title = heading[match.end():] if match else ""
    if not re.search(r"[^\W\d_]", title):
        if not re.search(r"[^\W\d_]", heading):  # only a number: "12." is "Section 12"
            number = heading.strip(" .:)—–-")
            return (f"Section {number}", number) if number else (heading, "")
        return without_colons(heading), ""
    return without_colons(title[:1].upper() + title[1:]), match["number"].rstrip(".:)—–- ")


def without_colons(name):
    """A name without colons: one at the end is dropped ("Scenario 47:" is "Scenario 47") and one
    between two parts becomes a dash ("Game Variant: Solo Play" is "Game Variant — Solo Play")."""
    name = re.sub(r"\s*:+\s*$", "", name)
    return re.sub(r"\s*:+\s+", " — ", name)


def file_title(path, root=None, source=None):
    """A title for a file whose name does not say what it is, else None: the name a data file's
    top-level object gives itself ("44.json" holding `"name": "Tribal Assault"`), else for a file
    named only by a number its folder and the number ("data/scenarios/44.json" is "Scenario 44")."""
    if root is not None:
        top = root
        for _ in range(6):
            top = _unwrap(top)
            if top.type in OBJECTS or not top.named_children:
                break
            top = top.named_children[0]
        name = _record_name(top, source) if top.type in OBJECTS else None
        if name:
            return without_colons(name)
    stem = PurePosixPath(path).stem
    if re.search(r"[^\W\d_]", stem):
        return None
    folder = PurePosixPath(path).parent.name.replace("_", " ").replace("-", " ").strip()
    if not re.search(r"[^\W\d_]", folder):
        return None
    folder = folder[:-1] if folder.lower().endswith("s") and not folder.lower().endswith("ss") else folder
    return f"{folder[:1].upper()}{folder[1:]} {stem}"


def parse(text, language):
    """A file's bytes and the root of its parse tree."""
    source = text.encode("utf-8")
    return source, get_parser(language).parse(source).root_node


def _unwrap(node):
    while node.type in WRAPPERS and node.named_children:
        node = node.named_children[-1]
    return node


def _scalar(node, source):
    return source[node.start_byte:node.end_byte].decode("utf-8").strip().strip("\"'")


def _pairs(node, source):
    """(key, value node) for each pair of an object."""
    for pair in node.named_children:
        key, value = pair.child_by_field_name("key"), pair.child_by_field_name("value")
        if pair.type in PAIRS and key is not None and value is not None:
            yield _scalar(_unwrap(key), source), _unwrap(value)


def _scalars(node, source, records=True):
    """(key, value, line) for each value at any depth of a record or file, in file order. Without
    `records`, the records inside it are left out (for a whole file: what is not in a record,
    unnamed array elements included)."""
    stack = [(None, node)]
    while stack:
        key, node = stack.pop()
        if node.type in OBJECTS:
            stack.extend(reversed(list(_pairs(node, source))))
        elif node.type in ARRAYS:
            stack.extend((key, child) for child in map(_unwrap, reversed(node.named_children))
                         if records or child.type not in OBJECTS or not _record_name(child, source))
        elif node.type not in SCALARS:  # the document around the data
            stack.extend((key, child) for child in reversed(node.named_children))
        elif key:
            value = _scalar(node, source)
            if value and len(value) <= FACT_VALUE and "\n" not in value:
                yield key, value, node.start_point.row + 1


def concept_values(scalars):
    """The values among (key, value, line) that can be a concept several records share: words,
    not amounts, IDs, flags or the record's own name. One (key, value, line) for each value, the
    first, keyed by the value in lower case."""
    found = {}
    for key, value, line in scalars:
        if (key.lower() not in NAME_KEYS and CONCEPT_VALUE.fullmatch(value) and value.lower() not in NOT_CONCEPTS
                and term_key(value)):
            found.setdefault(value.lower(), (key, value, line))
    return found


def concept_name(value):
    """A concept's name from a data value: "inox-archer" is "Inox archer"."""
    words = " ".join(value.replace("_", " ").replace("-", " ").split())
    return words[:1].upper() + words[1:]


def _facts(node, source, records=True):
    """What a record says, as `key=value` for each value in it at any depth (each pair once, at
    most FACT_VALUES values for a key): enough to group records by what they hold. Without
    `records`, the records inside it are left out (for a whole file: what is not in a record,
    unnamed array elements included)."""
    values = {}
    for key, value, _ in _scalars(node, source, records):
        kept = values.setdefault(key, [])
        if value not in kept and len(kept) < FACT_VALUES:
            kept.append(value)
    text = ""
    for fact in (f"{key}={value}" for key, kept in values.items() for value in kept):
        if len(text) + len(fact) + 2 > FACTS_MAX:
            break
        text += ("; " if text else "") + fact
    return text


def _record_name(node, source):
    """The name an object gives itself: its name, title or label (with a letter in it). None for
    an unnamed one."""
    own = [(key, _scalar(value, source)) for key, value in _pairs(node, source) if value.type in SCALARS]
    for wanted in NAME_KEYS:
        for key, value in own:
            if (key.lower() == wanted and value and len(value) <= NAME_MAX and "\n" not in value
                    and re.search(r"[^\W\d_]", value)):
                return value
    return None


def records(text, language, parsed=None):
    """The data records of a JSON or YAML file, in file order: each named object that is an element
    of an array and is not inside another record (an unnamed one is part of the file, and so is
    what it holds). Yields (name, first line, last line, start byte, end byte, the key of the array
    it is in, its facts, its values that can be shared concepts)."""
    source, root = parsed or parse(text, language)
    found, stack = [], [(root, "")]
    while stack:
        node, collection = stack.pop()
        if node.type in ARRAYS:
            for child in map(_unwrap, node.named_children):
                name = _record_name(child, source) if child.type in OBJECTS else None
                if name:
                    end = child.end_point.row + (1 if child.end_point.column else 0)
                    found.append((name, child.start_point.row + 1, max(end, child.start_point.row + 1),
                                  child.start_byte, child.end_byte, collection, _facts(child, source),
                                  concept_values(_scalars(child, source))))
                elif child.type not in OBJECTS:
                    stack.append((child, collection))
        elif node.type in OBJECTS:
            stack.extend((value, key) for key, value in _pairs(node, source))
        else:
            stack.extend((child, collection) for child in node.named_children)
    return sorted(found, key=lambda record: record[3])


def symbols(text, language, parsed=None):
    source, root = parsed or parse(text, language)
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
    declarations = []  # (symbol id, file id, ids of the declarations around it, outermost first)
    fingerprints = []  # (path, fingerprint) of each file read, for the receipt
    # key -> boundaries -> kind -> path -> first (target id, line, name)
    targets = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
    # (container name, member name) -> path -> first (member id, line, data key or None); exact case
    members = defaultdict(dict)
    shared = defaultdict(dict)  # value in lower case -> holder (data file or record) -> (key, value, path, line)

    def add_node(id_, label, path, start, end, category, **extra):
        nodes[id_] = EntityNode(name=id_, label=label, properties={
            "path": path, "start_line": start, "end_line": end, "category": category, **extra,
        })

    def add_edge(source, target, label, **evidence):
        relations.append(Relation(source_id=source, target_id=target, label=label, properties=evidence))

    def add_target(id_, kind, path, line, name, key=None):
        # `key` is a data key's (name, line): the link goes to its file, and the key is the evidence.
        normalized = term_key(name)
        if normalized:
            targets[normalized[0]][normalized[1]][kind].setdefault(path, (id_, line, name, key))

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
                 1 if line_count else 0, line_count, category,
                 **({"title": file_title(relative)} if file_title(relative) else {}))
        if suffix in DOCUMENTS:
            # A section is contained in the nearest section above it with a shallower heading
            # (a question in its chapter), else in the document.
            above = []  # (level, section ID) of the sections the next one can be in
            for heading, start, end, content, level in sections(text):
                section_id = f"section:{identifier}:{start}"
                title, number = concept_title(heading)
                add_node(section_id, "section", relative, start, end, "doc", title=title, text=content,
                         **({"number": number} if number else {}))
                while above and above[-1][0] >= level:
                    above.pop()
                add_edge(above[-1][1] if above and level else file_id, section_id, "contains")
                if level:
                    above.append((level, section_id))
                documents.append((section_id, relative, start, content))
        else:
            add_target(file_id, "file", relative, 1, path.stem)
            language = LANGUAGES.get(suffix)
            if language:
                parsed = parse(text, language)
                if suffix in DATA:
                    # A data file is its own node, with the values outside its records as its facts,
                    # and one node per record. Its keys are not nodes: they are the names of values.
                    # A document that names a key links to the file, with the key as evidence.
                    nodes[file_id].properties["facts"] = _facts(parsed[1], parsed[0], records=False)
                    title = file_title(relative, parsed[1], parsed[0])
                    if title:
                        nodes[file_id].properties["title"] = title
                    for value, (key, raw, line) in concept_values(_scalars(parsed[1], parsed[0], records=False)).items():
                        shared[value][file_id] = (key, raw, relative, line)
                    on_line = {}  # line -> records that start on it
                    for name, start, end, _, _, collection, facts, values in records(text, language, parsed):
                        on_line[start] = on_line.get(start, 0) + 1
                        record_id = f"record:{identifier}:{start}" + (f":{on_line[start]}" if on_line[start] > 1 else "")
                        add_node(record_id, "data_record", relative, start, end, category, name=name, kind="record",
                                 collection=collection, facts=facts)
                        add_edge(file_id, record_id, "contains")
                        for value, (key, raw, line) in values.items():
                            shared[value][record_id] = (key, raw, relative, line)
                enclosing = []  # (name, end byte, kind) of declarations around the current one
                for name, start, end, start_byte, end_byte, declared in symbols(text, language, parsed):
                    while enclosing and enclosing[-1][1] <= start_byte:
                        enclosing.pop()
                    if suffix in DATA:
                        add_target(file_id, "data_key", relative, 1, name, key=(name, start))
                        for container in {path.stem, *(outer for outer, *_ in enclosing)}:
                            members[container, name].setdefault(relative, (file_id, 1, (name, start)))
                        enclosing.append((name, end_byte, declared, None))
                        continue
                    symbol_id = f"symbol:{identifier}:{start}:{name}"
                    if declared == "function" and enclosing and enclosing[-1][2] in CONTAINERS:
                        declared = "method"
                    add_node(symbol_id, "symbol", relative, start, end, category, name=name, kind=declared)
                    declarations.append((symbol_id, file_id, [outer[3] for outer in enclosing]))
                    add_target(symbol_id, "symbol", relative, start, name)
                    for container in {path.stem, *(outer for outer, *_ in enclosing)}:
                        members[container, name].setdefault(relative, (symbol_id, start, None))
                    enclosing.append((name, end_byte, declared, symbol_id))

    # A value that several data files or records share ("group": "solo") is a concept of its own:
    # each of them links to it, and so does a document that uses the word. It is cited where it is
    # first written.
    for value, holders in sorted(shared.items()):
        if len(holders) < CONCEPT_MIN:
            continue
        cited = sorted(holders.items(), key=lambda item: (item[1][2], item[1][3], item[0]))
        _, raw, first_path, first_line = cited[0][1]
        concept_id = f"concept:{quote(value, safe='')}"
        add_node(concept_id, "concept", first_path, first_line, first_line, "data", name=concept_name(raw), kind="concept",
                 value=raw, keys="; ".join(sorted({key for key, *_ in holders.values()})), shared_by=len(holders))
        for holder, (key, text, path, line) in cited:
            add_edge(holder, concept_id, "has_value", path=path, line=line, text=text, key=key)
        add_target(concept_id, "concept", first_path, first_line, concept_name(raw))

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
            for target_path, (target_id, target_line, key) in sorted(members[container, member].items()):
                if target_id not in linked:
                    linked.add(target_id)
                    add_edge(section_id, target_id, "mentions", path=doc_path,
                             line=start + content.count("\n", 0, begin), text=content[begin:end],
                             match="qualified", target_path=target_path, target_line=target_line,
                             **({"key": key[0], "key_line": key[1]} if key else {}))
        spans = code_spans(content)
        best = {}  # strongest, then earliest, occurrence of each term in the section
        uses, titled = Counter(), set()  # how often each term is used, and the terms in the heading
        heading = len(content.split("\n", 1)[0]) if content.startswith("#") else 0
        for key, boundaries, begin, end in find_terms(content, index, longest):
            uses[key, boundaries] += 1
            if begin < heading:
                titled.add((key, boundaries))
            kind = match_kind(content, begin, end, boundaries, spans)
            rank = MATCH_KINDS.index(kind)
            if ((kind != "weak" or include_weak or "concept" in targets[key][boundaries])
                    and rank < best.get((key, boundaries), (len(MATCH_KINDS),))[0]):
                best[key, boundaries] = rank, begin, end
        for (key_, boundaries), (rank, begin, end) in sorted(best.items(), key=lambda item: item[1][1:]):
            key = key_
            line = start + content.count("\n", 0, begin)
            text = content[begin:end]
            for target_kind, by_path in sorted(targets[key][boundaries].items()):
                for target_path, (target_id, target_line, name, key) in sorted(by_path.items()):
                    kind = MATCH_KINDS[rank]
                    # A one-word name in code (`Fire`) must match case exactly; `plan` is not Plan().
                    if kind == "code" and not boundaries and text != name:
                        kind = "weak"
                    # A plain word names a concept where the section is about it: the word is in its
                    # heading, or it uses the word several times. One passing use is not a reference.
                    if kind == "weak" and target_kind == "concept" and (
                            (key_, boundaries) in titled or uses[key_, boundaries] >= CONCEPT_USES):
                        kind = WORD_MATCH
                    if (kind != "weak" or include_weak) and target_id not in linked:
                        linked.add(target_id)
                        add_edge(section_id, target_id, "mentions", path=doc_path, line=line, text=text,
                                 match=kind, target_path=target_path, target_line=target_line,
                                 **({"key": key[0], "key_line": key[1]} if key else {}))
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
    # Only the code a document refers to, and the types of the code, are nodes; the rest is listed
    # as members of what is around it. A file implements its types; a type contains what is kept in it.
    referred = {relation.target_id for relation in relations if relation.label == "mentions"}
    kept = {symbol_id for symbol_id, _, _ in declarations
            if symbol_id in referred or nodes[symbol_id].properties["kind"] in CONCEPTS}
    listed = defaultdict(list)
    for symbol_id, file_id, around in dict((item[0], item) for item in declarations).values():  # once each
        holder = next((outer for outer in reversed(around) if outer in kept), None)
        if symbol_id in kept:
            add_edge(holder or file_id, symbol_id,
                     "implements" if holder is None and nodes[symbol_id].properties["kind"] in CONCEPTS else "contains")
        else:
            listed[holder or file_id].append(nodes.pop(symbol_id).properties["name"])
    for holder, names in listed.items():
        text = ""
        for name in dict.fromkeys(names):
            if len(text) + len(name) + 2 > MEMBERS_MAX:
                break
            text += ("; " if text else "") + name
        nodes[holder].properties["members"] = text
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
        elif node.label == "data_record":
            pass  # named from its values, which need not be spelt in the file as they are in the name
        elif node.label == "concept":
            if props["value"] not in lines[start - 1]:
                problems.append(f"{node.id}: value {props['value']!r} not found at line {start}")
        elif "name" in props and props["name"] not in "\n".join(lines[start - 1:end]):
            problems.append(f"{node.id}: {props['name']!r} not found at lines {start}-{end}")
    for _, edge, _ in store.graph.get_triplets():
        if edge.source_id not in nodes or edge.target_id not in nodes:
            problems.append(f"{edge.source_id} -{edge.label}-> {edge.target_id}: dangling edge")
            continue
        evidence = edge.properties
        name = f"{edge.source_id} -{edge.label}-> {edge.target_id}"
        if edge.label == "has_value":
            source = nodes[edge.source_id].properties
            if not text_at(evidence["path"], evidence["line"], evidence["text"]):
                problems.append(f"{name}: {evidence['text']!r} not at {evidence['path']}:{evidence['line']}")
            if evidence["path"] != source["path"] or (nodes[edge.source_id].label == "data_record" and not
                                                      source["start_line"] <= evidence["line"] <= source["end_line"]):
                problems.append(f"{name}: evidence is outside the source")
            if evidence["text"].lower() != nodes[edge.target_id].properties["value"].lower():
                problems.append(f"{name}: {evidence['text']!r} is not the concept's value")
        if edge.label in {"mentions", "links_to"}:
            if not text_at(evidence["path"], evidence["line"], evidence["text"]):
                problems.append(f"{name}: {evidence['text']!r} not at {evidence['path']}:{evidence['line']}")
            if evidence["path"] != nodes[edge.source_id].properties["path"]:
                problems.append(f"{name}: evidence path differs from source section")
        if edge.label == "mentions":
            target = nodes[edge.target_id].properties
            if (evidence["target_path"], evidence["target_line"]) != (target["path"], target["start_line"]):
                problems.append(f"{name}: target evidence differs from target node")
            # A data key is named in the evidence, and must still be in its file where it says.
            target_name = evidence.get("key") or target.get("name", PurePosixPath(target["path"]).stem)
            if "key" in evidence and not text_at(target["path"], evidence["key_line"], evidence["key"]):
                problems.append(f"{name}: key {evidence['key']!r} not at {target['path']}:{evidence['key_line']}")
            if evidence.get("match") == "qualified":
                container, _, member = evidence["text"].rpartition(".")
                # A data key's container is a key written above it in the same file.
                above = "\n".join((lines_of(target["path"]) or [])[:evidence["key_line"]]) if "key" in evidence else ""
                inside = container == PurePosixPath(target["path"]).stem or container in above or any(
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
