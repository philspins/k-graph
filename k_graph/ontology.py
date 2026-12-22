"""Group a knowledge graph's nodes into a tree of concepts: domains, sub-domains, subjects and entities.

No model is involved, so the same graph always gives the same tree:

- Domains and sub-domains can be named by concept in a rules file (`.kgraph-ontology` in the
  repository's `.k-graph` folder): each line maps a path pattern to a domain and, optionally, a
  sub-domain, such as `Rules engine > Combat: ^Assets/Gh/Core/Combat/`. The first rule that
  matches a file places it. Rules are written by a person or an AI agent (`--brief` prints what one needs);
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
- A subject is an optional level between a sub-domain and its entities, for a sub-domain with too
  many of them (more than `--subject-min`, default 60). A rules file names subjects by concept
  with lines such as `subject Combat: attack|damage|wound`, a regex searched for in an entity's
  name and the start of its text (the first matching line wins; `subject Name @ Domain >
  Sub-domain: regex` limits a line to one domain or sub-domain), and `subject Combat > Damage:
  regex` splits a subject again, to any depth. Without a matching rule the entities are grouped by
  the file they are in. An asset (an image, a PDF) that a document of the same sub-domain links to
  is placed as that document's linking section is, so a diagram sits with the text that shows it.
  A sub-domain with few entities has no subject level unless a line written for it (`@ Domain >
  Sub-domain`) divides it, so the tree is only as deep as it needs to be.
- Entities are the graph's nodes. A data record (an element of an array in a data file: one card
  of a deck) is one entity, and the keys inside it are its values, not entities of their own. A
  subject rule is also searched for in a record's values, written `key=value`, so records can be
  grouped by what they hold (`subject Ranged attacks: type=range\b`), and `subject * > Name:
  regex` divides every subject of a level the same way (each class's cards by kind of action).

Every level is a concept: what a group's contents are about. What a node *is* (a class, method,
test, document section, data key, image: `node_type`) is not a level of the tree. It is a fact
about each entity, kept for filtering and for describing what a group holds (`Ontology.kinds`).
"""

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

LEVELS = ("domain", "subdomain", "subject", "entity")
SUBDOMAINS = 8
SUBJECT_MIN = 60  # entities in one sub-domain before they are split into subjects
GROUP_MAX = 10  # sections in a group before it is split by the headings they are under
SUBJECT_TEXT = 400  # characters of an entity's text that a subject rule is searched for in
SUBJECT_PREFIX = "subject "
OTHER_SUBJECT = "Other"
ANY_SUBJECT = "*"  # in `subject * > Name`, every subject of that level
RULES_FILE = ".kgraph-ontology"
RULES_PATH = f".k-graph/{RULES_FILE}"  # where a repository keeps its rules
RULES_CANDIDATES = (RULES_PATH, RULES_FILE)  # the repository root is the older place, still read
SUGGESTED_FILE = ".kgraph-ontology.suggested"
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
    """What a node in a k-graph graph (a dict from the graph JSON) is: a class, method, test, section,
    data key, image, ... A fact about the node, used to filter and describe; not a level of the tree."""
    label, props = node["label"], node["properties"]
    path = props["path"]
    if label == "asset":
        return ASSET_TYPES.get(PurePosixPath(path).suffix.lower(), "asset")
    if label in ("document", "section"):
        return label
    if label == "data_key":
        return "data key"
    if label == "data_record":
        return "data record"
    if label == "concept":
        return "concept"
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


LABEL_CATEGORIES = {"section": "doc", "document": "doc", "symbol": "code", "data_key": "data",
                    "data_record": "data", "concept": "data", "asset": "asset"}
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


class SubjectRule:
    """A rules-file line `subject Name: regex`: entities whose name or start of text matches
    `pattern` (ignoring case) belong to the subject `name`. `subject Name @ Domain > Sub-domain:
    regex` applies only to that domain (and sub-domain, if given), so a rule about the rulebook
    does not rename subjects of tests or data. `subject Play overview > Ability cards: regex`
    splits the subject "Play overview" (named by a rule, or from its file) further, to any depth,
    and `subject * > Ability cards: regex` splits every subject of that level."""

    def __init__(self, path, pattern, domain=None, subdomain=None, line=0):
        # `path` is the subject's name, or a tuple of names from a top-level subject down.
        self.path = (path,) if isinstance(path, str) else tuple(path)
        self.name = self.path[-1]
        self.domain, self.subdomain, self.line = domain, subdomain, line
        # `^` and `$` are the ends of a line: of the name, so `^(Long rest|Short rest)$` names entities.
        self.pattern = re.compile(pattern, re.IGNORECASE | re.MULTILINE)

    def applies(self, domain, subdomain):
        return (self.domain in (None, domain)) and (self.subdomain in (None, subdomain))

    def divides(self, prefix):
        """True if this rule names a subject directly under the subjects named in `prefix`
        (outermost first); `*` in the rule stands for any one of them."""
        parents = self.path[:-1]
        return len(parents) == len(prefix) and all(parent in (ANY_SUBJECT, name) for parent, name in zip(parents, prefix))

    def __repr__(self):
        return f"SubjectRule({self.name!r}: {self.pattern.pattern!r})"


def parse_rules(text, source=RULES_FILE):
    """Rules from the text of a rules file. Each line is `Domain > Sub-domain: regex` or
    `Domain: regex`; the regex is searched for in repository-relative paths. A line
    `subject Name: regex` names a subject instead (see SubjectRule). Blank lines and
    lines starting with # are ignored. Raises ValueError for a line it cannot read."""
    rules = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        target, colon, pattern = line.partition(":")
        if target.lower().startswith(SUBJECT_PREFIX):
            names, at, scope = (part.strip() for part in target[len(SUBJECT_PREFIX):].partition("@"))
            path = [part.strip() for part in names.split(">")]
            domain, _, subdomain = (part.strip() for part in scope.partition(">"))
            pattern = pattern.strip()
            if (not colon or not all(path) or path[-1] == ANY_SUBJECT or not pattern or (at and not domain)
                    or (">" in scope and not subdomain)):
                raise ValueError(f"{source}:{number}: expected 'subject Name: regex', 'subject Name > Sub-name: "
                                 "regex' or 'subject Name @ Domain > Sub-domain: regex'")
            try:
                rules.append(SubjectRule(path, pattern, domain or None, subdomain or None, number))
            except re.error as error:
                raise ValueError(f"{source}:{number}: bad regex {pattern!r}: {error}") from None
            continue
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


def find_rules(repository):
    """A repository's rules file: the one in its .k-graph folder, else one at its root (the older
    place). None if it has neither."""
    paths = (Path(repository) / name for name in RULES_CANDIDATES)
    return next((path for path in paths if path.is_file()), None)


def entity_name(node):
    """What an entity is called: its name or title, or for a file its file name."""
    props = node["properties"]
    return props.get("name") or props.get("title") or props["path"].rsplit("/", 1)[-1]


def matching_subject_rule(node, rules):
    """The first subject rule that matches a node's name, the start of its text or (a data
    record) its values, or None."""
    props = node["properties"]
    haystack = (f"{entity_name(node)}\n{(props.get('text') or '')[:SUBJECT_TEXT]}\n{props.get('facts') or ''}"
                f"\n{props.get('members') or ''}")
    return next((rule for rule in rules if rule.pattern.search(haystack)), None)


def subject_for(node, rules):
    """The name of the first subject rule that matches a node, or None."""
    rule = matching_subject_rule(node, rules)
    return rule.name if rule else None


def file_subject(node):
    """A subject from the file a node is in: its name without a number prefix, extension or
    separators ("03-round-overview.md" gives "Round overview")."""
    stem = PurePosixPath(node["properties"]["path"]).stem
    words = re.sub(r"^[\d._ -]+", "", stem)
    words = re.sub(r"[_\-.]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", words)).strip()
    return (words[:1].upper() + words[1:]) if words else stem


def _named_key(name):
    """A sub-domain key for a rule's sub-domain; `=` keeps it apart from folder paths and `*other*`."""
    return f"={name}"


class Ontology:
    """The tree for a graph's nodes. `items` maps an item ID to its level, name, parent and count;
    `placement` maps a node ID to its (domain, sub-domain) item IDs, followed by its subjects,
    outermost first, when its sub-domain was split into subjects. `kinds` maps a sub-domain's ID
    to how many nodes of each type it holds, to describe it. `edges` (the graph's relations) let
    an asset take the subject of the document that links to it; without them it is placed by its
    own file. `parts` maps a node that is one of a data record's values (a key inside it) to the
    record: such a node is not an entity of the tree and has no placement of its own (`place`
    gives the record's)."""

    def __init__(self, nodes, subdomains=SUBDOMAINS, rules=(), subject_min=SUBJECT_MIN, edges=()):
        subject_rules = [rule for rule in rules if isinstance(rule, SubjectRule)]
        rules = [rule for rule in rules if isinstance(rule, Rule)]
        self.items = {}
        self.placement = {}
        self.roots = []
        self.rule_hits = Counter()  # rule -> files (or entities, for a subject rule) it placed
        self.kinds = {}
        self.ruled = set()  # items whose subjects were named by rules, not taken from file names
        self._shown_by = defaultdict(list)  # asset -> the nodes that link to it
        self._heading = {}  # section -> the section it is under (its chapter)
        self._holders = defaultdict(list)  # concept (a value data shares) -> the files and records that hold it
        for edge in edges:
            if edge["label"] == "has_value":
                self._holders[edge["target_id"]].append(edge["source_id"])
            if (edge["label"] == "contains" and nodes.get(edge["source_id"], {}).get("label") == "section"
                    and nodes.get(edge["target_id"], {}).get("label") == "section"):
                self._heading[edge["target_id"]] = edge["source_id"]
            target = nodes.get(edge["target_id"])
            if target and target["label"] == "asset" and edge["label"] not in ("contains", "implements") and edge["source_id"] in nodes:
                self._shown_by[edge["target_id"]].append(edge["source_id"])
        self.parts = {node_id: node["properties"]["record"] for node_id, node in nodes.items()
                      if node["properties"].get("record") in nodes}
        # Files that are not knowledge themselves are not entities of the tree: an image or other
        # asset belongs to what shows it, and a code file to the type it implements. `place` gives
        # where that is; an asset nothing links to has no place.
        self.attached = {node_id for node_id, node in nodes.items() if node["label"] == "asset"}
        for asset, sources in self._shown_by.items():
            # The file that links to it most decides; the first of its nodes that does is the host.
            files = Counter(nodes[source]["properties"]["path"] for source in sources)
            most = min(files, key=lambda path: (-files[path], path))
            self.parts[asset] = min(source for source in sources if nodes[source]["properties"]["path"] == most)
        for edge in edges:
            source, target = nodes.get(edge["source_id"]), nodes.get(edge["target_id"])
            if (edge["label"] in ("contains", "implements") and source and target and target["label"] == "symbol"
                    and source["label"] == "file" and source["properties"].get("category") == "code"):
                self.attached.add(edge["source_id"])
                if edge["label"] == "implements" or edge["source_id"] not in self.parts:
                    self.parts.setdefault(edge["source_id"], edge["target_id"])
        # A group made from a file is named by the file's title where its name says nothing: a data
        # file that names itself, or a file named only by a number.
        self._titles = {node["properties"]["path"]: node["properties"]["title"] for node in nodes.values()
                        if node["properties"].get("title") and (node["label"] == "file" or (
                            node["label"] == "document"
                            and not re.search(r"[^\W\d_]", PurePosixPath(node["properties"]["path"]).stem)))}
        by_file = defaultdict(list)
        for node_id, node in nodes.items():
            if node_id not in self.parts and node_id not in self.attached:
                by_file[tuple(node["properties"]["path"].split("/"))].append(node_id)
        # domain -> sub-domain named by a rule (None: split by folder) -> files
        placed = defaultdict(lambda: defaultdict(list))
        for file, members in by_file.items():
            path = "/".join(file)
            rule = next((rule for rule in rules if rule.pattern.search(path)), None)
            if rule:
                self.rule_hits[rule] += 1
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
                members = [node_id for file in files for node_id in by_file[file]]
                for node_id in members:
                    self.placement[node_id] = (domain_id, sub_id)
                self.kinds[sub_id] = Counter(node_type(nodes[node_id]) for node_id in members)
                self.items[sub_id]["count"] = len(members)
                self.items[domain_id]["count"] += len(members)
                applicable = [rule for rule in subject_rules if rule.applies(name, title)]
                if len(members) > subject_min:
                    self._add_subjects(nodes, f"{name}|{key}", sub_id, members, applicable)
                elif any(rule.subdomain for rule in applicable) or len(members) > GROUP_MAX:
                    # A small sub-domain is split only by lines written for it (`@ Domain > Sub-domain`),
                    # or by the headings of its sections.
                    self._add_subjects(nodes, f"{name}|{key}", sub_id, members,
                                       [rule for rule in applicable if rule.subdomain], by_file=False)

    def _add_subjects(self, nodes, key, sub_id, members, rules, by_file=True):
        """Split a sub-domain's entities into subjects: by rule, else (a large one) by the file they
        are in. Leaves the sub-domain unsplit when that would make a single subject."""
        # An asset is placed as the node that shows it is: the one in the file of this sub-domain
        # that links to it most.
        inside, hosts = set(members), {}
        for node_id in members:
            shown = [source for source in self._shown_by.get(node_id, ()) if source in inside]
            if shown:
                files = Counter(nodes[source]["properties"]["path"] for source in shown)
                most = min(files, key=lambda path: (-files[path], path))
                hosts[node_id] = min(source for source in shown if nodes[source]["properties"]["path"] == most)
        self._split(nodes, key, sub_id, members, rules, (), hosts, by_file)

    def _split(self, nodes, key, parent_id, members, rules, prefix, hosts, by_file=True):
        """Split `members` into the subjects under `parent_id`, then split each one the rules
        `subject <prefix> > Name` name further (however few entities it holds). A node in `hosts`
        (an asset) goes wherever its host goes."""
        placed_as = lambda node_id: nodes[hosts.get(node_id, node_id)]  # noqa: E731
        level_rules = [rule for rule in rules if rule.divides(prefix)]
        matched = {node_id: matching_subject_rule(placed_as(node_id), level_rules) for node_id in members} \
            if level_rules else {}
        if any(matched.values()):
            self.ruled.add(parent_id)
            self.rule_hits.update(rule for rule in matched.values() if rule)
            subjects = {node_id: rule.name if rule else OTHER_SUBJECT for node_id, rule in matched.items()}
        else:
            subjects = None
            if not prefix and by_file:
                subjects = self._small_to_other(
                    {node_id: self._titles.get(placed_as(node_id)["properties"]["path"])
                     or file_subject(placed_as(node_id)) for node_id in members})
            if (not subjects or len(set(subjects.values())) < 2) and len(members) > GROUP_MAX:
                subjects = self._chapters(nodes, members, hosts)
            if not subjects:
                return
        # A concept that data shares (a value several records hold) goes where most of the records
        # that hold it go, unless a rule placed it; one spread over many groups goes with the leftovers.
        for node_id in members:
            if nodes[node_id]["label"] == "concept" and not matched.get(node_id):
                held = Counter(subjects[holder] for holder in self._holders.get(node_id, ()) if holder in subjects)
                name, most = held.most_common(1)[0] if held else (OTHER_SUBJECT, 0)
                subjects[node_id] = name if most * 2 > sum(held.values()) else OTHER_SUBJECT
        counts = Counter(subjects.values())
        if len(counts) < 2:
            return
        # Largest first, with the leftovers last.
        order = sorted(counts, key=lambda name: (name == OTHER_SUBJECT, -counts[name], name))
        ids = {name: self._add("subject", f"subject:{key}|{'|'.join(prefix + (name,))}", name, "", parent_id)
               for name in order}
        for node_id in members:
            subject_id = ids[subjects[node_id]]
            self.placement[node_id] += (subject_id,)
            self.items[subject_id]["count"] += 1
        for name in order:
            if name != OTHER_SUBJECT:
                self._split(nodes, key, ids[name], [n for n in members if subjects[n] == name], rules,
                            prefix + (name,), hosts)

    @staticmethod
    def _small_to_other(subjects):
        """Subjects with fewer than 3 entities merged into Other."""
        small = {name for name, count in Counter(subjects.values()).items() if count < 3}
        return {node_id: OTHER_SUBJECT if name in small else name for node_id, name in subjects.items()}

    def _chapters(self, nodes, members, hosts):
        """{entity: chapter} for a group of a document's sections: each is put under the heading
        it is in, at the first level of headings where they part ("Player rules", "Monster turns"
        for the questions of a FAQ). A heading is grouped with what is under it. None if the
        headings do not divide them."""
        chains = {}
        for node_id in members:
            section = hosts.get(node_id, node_id)
            if nodes[section]["label"] != "section":
                continue
            chain = [section]
            while chain[-1] in self._heading and len(chain) < 20:
                chain.append(self._heading[chain[-1]])
            chains[node_id] = chain[::-1]  # outermost heading first
        if len(chains) <= GROUP_MAX:
            return None
        shared = 0  # how many headings all of them are under (a heading counts as under itself)
        longest = max(len(chain) for chain in chains.values())
        while shared < longest and len({chain[shared] if len(chain) > shared else None
                                        for chain in chains.values()}) == 1:
            shared += 1
        chapter = lambda chain: chain[min(shared, len(chain) - 1)]  # noqa: E731
        name = lambda section: nodes[section]["properties"].get("title", "").strip(" :") or OTHER_SUBJECT  # noqa: E731
        subjects = self._small_to_other({node_id: name(chapter(chains[node_id])) if node_id in chains
                                         else OTHER_SUBJECT for node_id in members})
        return subjects if len(set(subjects.values()) - {OTHER_SUBJECT}) >= 2 else None

    def _add(self, level, item_id, name, path, parent):
        # `depth` is the item's position in a node's placement: subjects can nest, so it is not
        # always the level's position in LEVELS.
        self.items[item_id] = {"id": item_id, "level": level, "name": name, "path": path,
                               "parent": parent, "count": 0, "children": [],
                               "depth": self.items[parent]["depth"] + 1 if parent else 0}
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

    def place(self, node_id):
        """Where a node is in the tree: its placement, or for one of a record's values the
        record's. None for a node the tree does not hold."""
        for _ in range(3):  # an image shown by a file that is itself part of a type
            if node_id in self.placement or node_id not in self.parts:
                break
            node_id = self.parts[node_id]
        return self.placement.get(node_id)

    def leaves(self):
        """The innermost groups: {item ID: IDs of the entities directly in it}."""
        groups = defaultdict(list)
        for node_id, place in self.placement.items():
            groups[place[-1]].append(node_id)
        return groups

    def members(self, item_id):
        """IDs of the entities under an item (all of them for None)."""
        if item_id is None:
            return list(self.placement)
        level = self.items[item_id]["depth"]
        return [node_id for node_id, place in self.placement.items() if len(place) > level and place[level] == item_id]

    def tree(self, entities=False):
        """The ontology as nested dicts; with entities, each innermost item lists its node IDs."""
        members = defaultdict(list)
        if entities:
            for node_id, place in sorted(self.placement.items()):
                members[place[-1]].append(node_id)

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
    """A text outline of the tree: domains, their sub-domains, and what each one mostly holds."""
    lines = []
    for domain_id in ontology.roots:
        domain = ontology.items[domain_id]
        lines.append(f"{domain['name']} ({domain['count']:,})")
        if depth < 2:
            continue
        for sub_id in domain["children"]:
            sub = ontology.items[sub_id]
            counts = ontology.kinds[sub_id]
            kinds = ", ".join(f"{count:,} {kind}" for kind, count in
                              sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:types])
            more = ", ..." if len(counts) > types else ""
            lines.append(f"  {sub['name']} ({sub['count']:,}): {kinds}{more}")
    return "\n".join(lines)


# What a node can be, as words: a group named after one of these is named after a kind of file
# or code, not after a concept.
KIND_WORDS = {"class", "method", "function", "interface", "struct", "enum", "record", "symbol", "section",
              "document", "data key", "data file", "code file", "file", "image", "type"}


def names_a_kind(name):
    """True for a group name that is a kind of file or code ("Classes", "Sections", "Data keys")."""
    word = " ".join(name.lower().split())
    return word in KIND_WORDS or (word.endswith("es") and word[:-2] in KIND_WORDS) or word[:-1] in KIND_WORDS


def sample_names(nodes, members):
    """Sorted names of the entities that say what a group is about: its documents, sections, code
    symbols and data records, or every entity if there are too few of those (a group of data keys
    or images)."""
    telling = [node_id for node_id in members
               if nodes[node_id]["label"] in ("document", "section", "symbol", "data_record")]
    chosen = telling if len(telling) >= 10 else members
    return sorted({nodes[node_id]["properties"].get("name") or nodes[node_id]["properties"].get("title") or ""
                   for node_id in chosen} - {""})


def brief(nodes, depth=4, names=6, subject_min=SUBJECT_MIN, samples=15, edges=(), rules=()):
    """A summary of the repository's folders for an agent writing a rules file: each folder (to
    `depth` levels) with its node count, commonest types and a few names found in it, then the
    sub-domains large enough to need subjects, with a spread of their entities' names."""
    folders = defaultdict(list)
    for node_id, node in nodes.items():
        parts = node["properties"]["path"].split("/")[:-1]
        folders["/".join(parts[:depth]) or "(top level)"].append(node)
    lines = [f"# {len(nodes):,} nodes in {len(folders)} folders (up to {depth} levels). For each: nodes, "
             "commonest types, some names.",
             f"# Write {RULES_PATH} lines as 'Domain > Sub-domain: regex' (first match wins).", ""]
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
    ontology = Ontology(nodes, rules=rules, subject_min=subject_min, edges=edges)
    large = [item for item in ontology.items.values()
             if item["level"] == "subdomain" and item["count"] > subject_min]
    if large:
        lines += ["", f"# Sub-domains with more than {subject_min} entities. Group each one's entities by concept "
                      f"with lines '{SUBJECT_PREFIX}Name: regex' (searched for, ignoring case, in an entity's name "
                      "and the start of its text; first match wins; the rest go to 'Other'). Name a subject after "
                      "what its entities are about, never after a kind of file or code. Names, sampled evenly:"]
        for item in sorted(large, key=lambda item: (-item["count"], item["id"])):
            names_here = sample_names(nodes, ontology.members(item["id"]))
            step = max(1, len(names_here) // samples)
            where = " › ".join(i["name"] for i in ontology.lineage(item["id"]))
            lines.append(f"{where} ({item['count']:,}): " + "; ".join(n[:60] for n in names_here[::step][:samples]))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Group a k-graph graph's nodes into domains, sub-domains, subjects and entities.")
    parser.add_argument("graph", type=Path, help="Graph JSON written by k-graph")
    parser.add_argument("--output", type=Path, help="Write the tree, with each innermost group's node IDs, as JSON")
    parser.add_argument("--rules", type=Path, metavar="PATH",
                        help=f"Rules file naming domains and sub-domains by concept (e.g. <repository>/{RULES_PATH})")
    parser.add_argument("--brief", action="store_true",
                        help="Print the repository's folders with what they hold, for writing a rules file")
    parser.add_argument("--subject-min", type=int, default=SUBJECT_MIN, metavar="N",
                        help=f"Split a sub-domain with more than N entities into subjects (default {SUBJECT_MIN})")
    parser.add_argument("--suggest", action="store_true",
                        help="Ask a model to propose a rules file, or with --rules lines to add to that one "
                             "(opt-in; sends folder, type and entity names and values shared by data records, "
                             "never source code or text; see "
                             "--prompt-only). Does only this: run again without it for the tree")
    parser.add_argument("--prompt-only", action="store_true",
                        help="With --suggest: print the prompt instead of sending it, to use with any model or agent")
    parser.add_argument("--rules-from", type=Path, metavar="FILE",
                        help="With --suggest: check a model's answer saved in FILE instead of calling a model")
    parser.add_argument("--suggest-output", type=Path, metavar="PATH",
                        help=f"With --suggest: where to write the proposed rules (default {SUGGESTED_FILE} next to the graph)")
    parser.add_argument("--model", metavar="ID", help="With --suggest: the Anthropic model (default: see k_graph/suggest.py)")
    parser.add_argument("--yes", action="store_true", help="With --suggest: send without asking first")
    parser.add_argument("--deepen", type=int, default=0, metavar="N",
                        help="With --suggest: up to N rounds of dividing the groups that still hold more than 10 "
                             "entities, a few groups per request, shown with all their names. With --rules, only this "
                             "is asked")
    parser.add_argument("--subdomains", type=int, default=SUBDOMAINS, metavar="N",
                        help=f"About how many sub-domains to make in each domain (default {SUBDOMAINS})")
    args = parser.parse_args(argv)
    if args.subdomains < 1:
        parser.error("--subdomains must be at least 1")
    try:
        graph = json.loads(args.graph.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.exit(1, f"k-graph-ontology: {error}\n")
    nodes, edges = graph.get("nodes", {}), list(graph.get("relations", {}).values())
    try:
        rules = load_rules(args.rules) if args.rules else []
    except (OSError, ValueError) as error:
        parser.exit(1, f"k-graph-ontology: {error}\n")
    if args.brief:
        print(brief(nodes, subject_min=args.subject_min, edges=edges, rules=rules))
        return
    if args.suggest:
        from .suggest import run
        raise SystemExit(run(args, nodes, edges))
    ontology = Ontology(nodes, args.subdomains, rules, args.subject_min, edges)
    if args.output:
        data = {"graph": args.graph.name, "levels": list(LEVELS), "domains": ontology.tree(entities=True)}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"Wrote {len(ontology.roots)} domains and {len(nodes):,} entities to {args.output}", file=sys.stderr)
    print(outline(ontology))


if __name__ == "__main__":
    main()
