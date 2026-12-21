"""Group a knowledge graph's nodes into a tree: domains, sub-domains, types and entities.

No model is involved, so the same graph always gives the same tree:

- Domains and sub-domains can be named by concept in a rules file (`.kgraph-ontology` at the
  repository root): each line maps a path pattern to a domain and, optionally, a sub-domain,
  such as `Rules engine > Combat: ^Assets/Gh/Core/Combat/`. The first rule that matches a file
  places it. Rules are written by a person or an AI agent (`--brief` prints what one needs);
  k-graph only applies them, so the tree stays the same for the same graph and rules.
- A file no rule matches goes to the domain for what it is: documentation, source code, tests,
  data, assets, configuration, build/CI/tooling, or third-party code. That comes from the
  file's category (from its extension) and its path, with the rules in `file_domain`.
- A domain's files that no rule gives a sub-domain are split by folder into a few groups of similar size: the largest
  directory is split into its subdirectories until there are about as many groups as asked for,
  at most two directory levels down (a directory holding most of the domain is split even when
  there are already enough groups, and the smallest groups are then folded into "other"). A
  directory with fewer files than twice that number is not split, nor one with a single
  subdirectory and no files of its own (that one is skipped over).
  A file weighs the square root of its node count, so a folder of images or a few large data
  files do not dominate.
- A type is what a node is: a class, method, test, document section, data key, image, ...
- Entities are the graph's nodes.
"""

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

LEVELS = ("domain", "subdomain", "type", "entity")
SUBDOMAINS = 8
RULES_FILE = ".kgraph-ontology"
ASSET_TYPES = {
    **dict.fromkeys((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".tga", ".tif", ".tiff", ".psd"),
                    "image"),
    **dict.fromkeys((".wav", ".mp3", ".ogg"), "audio"),
    **dict.fromkeys((".fbx", ".obj", ".blend"), "3D model"),
    **dict.fromkeys((".ttf", ".otf"), "font"),
    ".pdf": "PDF",
}
TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testing"}

# Domains, in the order they are listed when two are the same size.
DOCUMENTATION, SOURCE, TESTS, DATA, ASSETS = "Documentation", "Source code", "Tests", "Data", "Assets"
CONFIGURATION, BUILD, THIRD_PARTY = "Configuration", "Build, CI and tooling", "Third-party"
DOMAIN_ORDER = (DOCUMENTATION, SOURCE, TESTS, DATA, ASSETS, CONFIGURATION, BUILD, THIRD_PARTY)
THIRD_PARTY_DIRS = {"vendor", "vendors", "third_party", "third-party", "thirdparty", "external", "extern",
                    "node_modules", "plugins", "textmesh pro"}
BUILD_DIRS = {"tools", "tool", "scripts", "script", "build", "ci", ".circleci", ".buildkite", "devops"}
BUILD_FILES = {"dockerfile", "makefile", "jenkinsfile", ".gitlab-ci.yml", "azure-pipelines.yml",
               "docker-compose.yml", "docker-compose.yaml", "action.yml", "action.yaml", "justfile",
               "taskfile.yml", "noxfile.py", "tox.ini"}
CONFIG_DIRS = {".github", ".vscode", ".idea", ".claude", ".devcontainer", ".config", "config", "configs",
               "settings", "projectsettings", "packages"}
CONFIG_FILES = {"package.json", "package-lock.json", "pyproject.toml", "setup.cfg", "pipfile", "cargo.toml",
                "go.mod", "composer.json", "gemfile", "manifest.json", "packages-lock.json"}
CONFIG_SUFFIXES = (".toml", ".ini", ".cfg", ".conf", ".config", ".editorconfig", ".properties", ".asmdef",
                   ".csproj", ".sln", ".props", ".targets")


def is_test_path(path):
    """True for files in a test directory (tests/, Gh.Core.Tests/) or named like a test file."""
    parts = path.split("/")
    for part in parts[:-1]:
        lower = part.lower()
        if lower in TEST_DIRS or lower.endswith((".tests", "_tests", "-tests", ".test")) or part.endswith("Tests"):
            return True
    stem = parts[-1].split(".", 1)[0] if not parts[-1].startswith(".") else parts[-1]
    lower = parts[-1].lower()
    return (stem.lower().startswith("test_") or stem.lower().endswith(("_test", "_spec"))
            or stem.endswith(("Tests", "Test")) or ".test." in lower or ".spec." in lower)


def file_domain(path, category):
    """The domain of a file from its repository-relative path and category (doc, code, data,
    asset): what the file is for, not where it is."""
    parts = path.split("/")
    folders = [part.lower() for part in parts[:-1]]
    name = parts[-1].lower()
    if THIRD_PARTY_DIRS.intersection(folders):
        return THIRD_PARTY
    if category == "asset":
        return ASSETS
    if path.startswith(".github/workflows/") or name in BUILD_FILES or (folders and folders[0] in BUILD_DIRS
                                                                        and category != "doc"):
        return BUILD
    if category == "doc":
        return DOCUMENTATION
    if is_test_path(path):
        return TESTS
    if category == "code":
        return SOURCE
    if (CONFIG_DIRS.intersection(folders[:1]) or name in CONFIG_FILES or name.startswith(".")
            or name.endswith(CONFIG_SUFFIXES) or "settings" in name or ".config." in name):
        return CONFIGURATION
    return DATA


def node_type(node):
    """The ontology type of a node in a k-graph graph (a dict from the graph JSON)."""
    label, props = node["label"], node["properties"]
    path = props["path"]
    if label == "asset":
        return ASSET_TYPES.get(PurePosixPath(path).suffix.lower(), "asset")
    if label in ("document", "section"):
        return label
    if label == "data_key":
        return "data key"
    test = is_test_path(path)
    if label == "file":
        if path.startswith(".github/workflows/"):
            return "workflow"
        if test:
            return "test file"
        return "data file" if props.get("category") == "data" else "code file"
    if label == "symbol":
        kind = props.get("kind", "symbol")  # graphs built before kinds were recorded
        if test and kind in ("method", "function"):
            return "test"
        if test and kind == "class":
            return "test class"
        return kind
    return label


class _Group:
    """A set of files: everything under `prefix`, or (loose) only the files directly in it."""

    def __init__(self, prefix, files, weights, loose=False, name=None, splits=0):
        self.prefix, self.files, self.loose = prefix, files, loose
        self.name = name
        self.splits = splits  # how many times a directory was split to make this group
        self.weights = weights
        self.size = sum(weights[file] for file in files)

    @property
    def key(self):
        if self.name:
            return f"*{self.name}*"  # not a folder path, so a real folder named "other" is distinct
        path = "/".join(self.prefix)
        return f"{path}/*" if self.loose else path or "*"

    def split(self):
        """Child groups: one per subdirectory, plus the files directly here; None if unsplittable."""
        if self.loose or self.name:
            return None
        depth = len(self.prefix)
        children = defaultdict(list)
        here = []
        for file in self.files:
            (children[file[depth]] if len(file) > depth + 1 else here).append(file)
        level = self.splits + (1 if len(children) > 1 or here else 0)
        groups = [_Group(self.prefix + (name,), files, self.weights, splits=level)
                  for name, files in sorted(children.items())]
        if here and groups:
            groups.append(_Group(self.prefix, here, self.weights, loose=True, splits=level))
        return groups or None


def partition(weights, target, depth=2):
    """Split files (tuples of path parts, each with a weight) into about `target` directory groups
    of similar total weight, splitting directories at most `depth` levels down."""
    files = sorted(weights)
    groups = [_Group(common_prefix(files), files, weights)]
    total = groups[0].size
    while True:
        # A directory holding a single subdirectory says nothing: skip down to the subdirectory.
        collapsed = False
        for index, group in enumerate(groups):
            parts = group.split()
            if parts and len(parts) == 1:
                groups[index] = parts[0]
                collapsed = True
        if collapsed:
            continue
        chosen = None
        for group in sorted(groups, key=lambda g: (-g.size, g.key)):
            parts = group.split()
            first = len(groups) == 1
            if not parts or group.splits >= depth or (not first and len(group.files) < 2 * target):
                continue
            if not first and (group.size * target < total or (len(groups) >= target and 2 * group.size < total)):
                break  # every remaining group is small enough, or there are enough and none dominates
            if not first and len(groups) - 1 + len(parts) > 2 * target:
                continue  # splitting this one would make too many groups
            chosen = group, parts
            break
        if chosen is None:
            break
        index = groups.index(chosen[0])
        groups[index:index + 1] = chosen[1]
    # Many tiny groups (a repository with dozens of top-level folders): fold the smallest together.
    if len(groups) > target:
        groups.sort(key=lambda g: (-g.size, g.key))
        keep, rest = groups[:target - 1], groups[target - 1:]
        groups = keep + [_Group((), [f for g in rest for f in g.files], weights, name="other")]
    return sorted(groups, key=lambda g: (-g.size, g.key))


def common_path(files):
    """The folder all files share, as a path ("" for none)."""
    return "/".join(common_prefix(sorted(files)))


def common_prefix(files):
    """The longest directory prefix shared by all files."""
    if not files:
        return ()
    first, last = min(files), max(files)
    prefix = []
    for a, b in zip(first[:-1], last[:-1]):
        if a != b:
            break
        prefix.append(a)
    return tuple(prefix)


LABEL_CATEGORIES = {"section": "doc", "document": "doc", "symbol": "code", "data_key": "data", "asset": "asset"}
DATA_SUFFIXES = (".json", ".yaml", ".yml", ".csv", ".toml")


def category(node):
    """A node's category; graphs written before categories existed get one from label and path."""
    props = node["properties"]
    if "category" in props:
        return props["category"]
    if node["label"] in LABEL_CATEGORIES:
        return LABEL_CATEGORIES[node["label"]]
    path = props["path"].lower()
    return "doc" if path.endswith((".md", ".markdown", ".txt", ".rst")) else \
        "data" if path.endswith(DATA_SUFFIXES) else "code"


def group_title(group, base=()):
    """A short name for a group, relative to the directory its parent covers."""
    if group.name:
        return group.name
    relative = group.prefix[len(base):] if group.prefix[:len(base)] == base else group.prefix
    path = "/".join(relative)
    if group.loose:
        path = path or "/".join(group.prefix)
        return f"{path} (files)" if path else "(top-level files)"
    return path or "/".join(group.prefix) or "(repository)"


class Rule:
    """One line of a rules file: files whose path matches `pattern` go to `domain` and, if given,
    `subdomain`."""

    def __init__(self, domain, subdomain, pattern, line=0):
        self.domain, self.subdomain, self.line = domain, subdomain, line
        self.pattern = re.compile(pattern)

    def __repr__(self):
        target = f"{self.domain} > {self.subdomain}" if self.subdomain else self.domain
        return f"Rule({target!r}: {self.pattern.pattern!r})"


def parse_rules(text, source=RULES_FILE):
    """Rules from the text of a rules file. Each line is `Domain > Sub-domain: regex` or
    `Domain: regex`; the regex is searched for in repository-relative paths. Blank lines and
    lines starting with # are ignored. Raises ValueError for a line it cannot read."""
    rules = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        target, colon, pattern = line.partition(":")
        domain, _, subdomain = (part.strip() for part in target.partition(">"))
        pattern = pattern.strip()
        if not colon or not domain or not pattern or (">" in target and not subdomain):
            raise ValueError(f"{source}:{number}: expected 'Domain > Sub-domain: regex' or 'Domain: regex'")
        try:
            rules.append(Rule(domain, subdomain or None, pattern, number))
        except re.error as error:
            raise ValueError(f"{source}:{number}: bad regex {pattern!r}: {error}") from None
    return rules


def load_rules(path):
    """Rules from a rules file (see parse_rules)."""
    path = Path(path)
    return parse_rules(path.read_text(encoding="utf-8"), path.name)


def _named_key(name):
    """A sub-domain key for a rule's sub-domain; `=` keeps it apart from folder paths and `*other*`."""
    return f"={name}"


class Ontology:
    """The tree for a graph's nodes. `items` maps an item ID to its level, name, parent and count;
    `placement` maps a node ID to its (domain, sub-domain, type) item IDs."""

    def __init__(self, nodes, subdomains=SUBDOMAINS, rules=()):
        self.items = {}
        self.placement = {}
        self.roots = []
        by_file = defaultdict(list)
        for node_id, node in nodes.items():
            by_file[tuple(node["properties"]["path"].split("/"))].append(node_id)
        # domain -> sub-domain named by a rule (None: split by folder) -> files
        placed = defaultdict(lambda: defaultdict(list))
        for file, members in by_file.items():
            path = "/".join(file)
            rule = next((rule for rule in rules if rule.pattern.search(path)), None)
            if rule:
                placed[rule.domain][rule.subdomain].append(file)
            else:
                # A file's own node decides; a graph without one (older graphs) uses its first node.
                first = nodes.get("file:" + path) or nodes[members[0]]
                placed[file_domain(path, category(first))][None].append(file)
        weights = {file: math.sqrt(len(members)) for file, members in by_file.items()}
        size = lambda files: sum(len(by_file[file]) for file in files)  # noqa: E731
        sizes = {name: sum(size(files) for files in subs.values()) for name, subs in placed.items()}
        order = {name: index for index, name in enumerate(DOMAIN_ORDER)}
        for name in sorted(placed, key=lambda name: (-sizes[name], order.get(name, -1), name)):
            domain_id = self._add("domain", "domain:" + name, name, "", None)
            self.roots.append(domain_id)
            named = {sub: files for sub, files in placed[name].items() if sub is not None}
            loose = placed[name].get(None, [])
            # (title, key, path, files) for each sub-domain
            subs = [(sub, _named_key(sub), common_path(files), files) for sub, files in named.items()]
            if loose:
                groups = partition({file: weights[file] for file in loose}, subdomains)
                base = common_prefix(loose)
                for group in groups:
                    title = (group_title(group, base) if len(groups) > 1 or named
                             else "/".join(group.prefix) or name)
                    subs.append((title, group.key, "" if group.name else "/".join(group.prefix), group.files))
            subs.sort(key=lambda sub: (-size(sub[3]), sub[0]))
            for title, key, path, files in subs:
                # Sub-domain IDs include the domain: each domain can have its own "docs" or "other".
                sub_id = self._add("subdomain", f"subdomain:{name}|{key}", title, path, domain_id)
                types = defaultdict(list)
                for file in files:
                    for node_id in by_file[file]:
                        types[node_type(nodes[node_id])].append(node_id)
                for type_name, members in sorted(types.items(), key=lambda item: (-len(item[1]), item[0])):
                    type_id = self._add("type", f"type:{name}|{key}|{type_name}", type_name, path, sub_id)
                    for node_id in members:
                        self.placement[node_id] = (domain_id, sub_id, type_id)
                    self.items[type_id]["count"] = len(members)
                    self.items[sub_id]["count"] += len(members)
                    self.items[domain_id]["count"] += len(members)

    def _add(self, level, item_id, name, path, parent):
        self.items[item_id] = {"id": item_id, "level": level, "name": name, "path": path,
                               "parent": parent, "count": 0, "children": []}
        if parent:
            self.items[parent]["children"].append(item_id)
        return item_id

    def lineage(self, item_id):
        """The item and its ancestors, from the domain down."""
        chain = []
        while item_id:
            chain.append(self.items[item_id])
            item_id = chain[-1]["parent"]
        return chain[::-1]

    def members(self, item_id):
        """IDs of the nodes under an item (all nodes for None)."""
        if item_id is None:
            return list(self.placement)
        level = LEVELS.index(self.items[item_id]["level"])
        return [node_id for node_id, place in self.placement.items() if place[level] == item_id]

    def type_names(self, scope=None):
        """Type name -> node count, over the nodes under scope."""
        counts = Counter()
        for node_id in self.members(scope):
            counts[self.items[self.placement[node_id][2]]["name"]] += 1
        return counts

    def tree(self, entities=False):
        """The ontology as nested dicts; with entities, each type lists its node IDs."""
        members = defaultdict(list)
        if entities:
            for node_id, (_, _, type_id) in sorted(self.placement.items()):
                members[type_id].append(node_id)

        def build(item_id):
            item = self.items[item_id]
            result = {key: item[key] for key in ("id", "level", "name", "path", "count")}
            if item["children"]:
                result["children"] = [build(child) for child in item["children"]]
            elif entities:
                result["entities"] = members[item_id]
            return result

        return [build(item_id) for item_id in self.roots]


def outline(ontology, depth=2, types=3):
    """A text outline of the tree: domains, their sub-domains, and each one's commonest types."""
    lines = []
    for domain_id in ontology.roots:
        domain = ontology.items[domain_id]
        lines.append(f"{domain['name']} ({domain['count']:,})")
        if depth < 2:
            continue
        for sub_id in domain["children"]:
            sub = ontology.items[sub_id]
            kinds = ", ".join(f"{ontology.items[t]['count']:,} {ontology.items[t]['name']}"
                              for t in sub["children"][:types])
            more = ", ..." if len(sub["children"]) > types else ""
            lines.append(f"  {sub['name']} ({sub['count']:,}): {kinds}{more}")
    return "\n".join(lines)


def brief(nodes, depth=4, names=6):
    """A summary of the repository's folders for an agent writing a rules file: each folder (to
    `depth` levels) with its node count, commonest types and a few names found in it."""
    folders = defaultdict(list)
    for node_id, node in nodes.items():
        parts = node["properties"]["path"].split("/")[:-1]
        folders["/".join(parts[:depth]) or "(top level)"].append(node)
    lines = [f"# {len(nodes):,} nodes in {len(folders)} folders (up to {depth} levels). For each: nodes, "
             "commonest types, some names.",
             f"# Write {RULES_FILE} lines as 'Domain > Sub-domain: regex' (first match wins).", ""]
    for folder in sorted(folders):
        members = folders[folder]
        kinds = Counter(node_type(node) for node in members).most_common(3)
        seen = []
        for node in members:
            if node["label"] in ("document", "symbol") and node_type(node) in (
                    "document", "class", "interface", "struct", "record", "enum", "function", "test class"):
                name = node["properties"].get("name") or node["properties"].get("title") or ""
                if name and name not in seen:
                    seen.append(name)
        sample = ", ".join(sorted(seen)[:names]) + (", ..." if len(seen) > names else "")
        kinds_text = ", ".join(f"{count:,} {kind}" for kind, count in kinds)
        lines.append(f"{folder}/ ({len(members):,}): {kinds_text}" + (f"; {sample}" if sample else ""))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Group a k-graph graph's nodes into domains, sub-domains, types and entities.")
    parser.add_argument("graph", type=Path, help="Graph JSON written by k-graph")
    parser.add_argument("--output", type=Path, help="Write the tree, with each type's node IDs, as JSON")
    parser.add_argument("--rules", type=Path, metavar="PATH",
                        help=f"Rules file naming domains and sub-domains by concept (e.g. <repository>/{RULES_FILE})")
    parser.add_argument("--brief", action="store_true",
                        help="Print the repository's folders with what they hold, for writing a rules file")
    parser.add_argument("--subdomains", type=int, default=SUBDOMAINS, metavar="N",
                        help=f"About how many sub-domains to make in each domain (default {SUBDOMAINS})")
    args = parser.parse_args(argv)
    if args.subdomains < 1:
        parser.error("--subdomains must be at least 1")
    try:
        nodes = json.loads(args.graph.read_text(encoding="utf-8")).get("nodes", {})
    except (OSError, ValueError) as error:
        parser.exit(1, f"k-graph-ontology: {error}\n")
    if args.brief:
        print(brief(nodes))
        return
    try:
        rules = load_rules(args.rules) if args.rules else []
    except (OSError, ValueError) as error:
        parser.exit(1, f"k-graph-ontology: {error}\n")
    ontology = Ontology(nodes, args.subdomains, rules)
    if args.output:
        data = {"graph": args.graph.name, "levels": list(LEVELS), "domains": ontology.tree(entities=True)}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"Wrote {len(ontology.roots)} domains and {len(nodes):,} entities to {args.output}", file=sys.stderr)
    print(outline(ontology))


if __name__ == "__main__":
    main()
