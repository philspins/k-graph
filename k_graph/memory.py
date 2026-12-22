"""A memory bank for coding agents: a repository's knowledge graph, plus notes agents save.

The graph answers "where is X", "which documents describe this file" and "what does this
section refer to", each answer with a path and line. Notes hold what the graph cannot: decisions,
gotchas and conventions an agent learned. Each note can be anchored to files, symbols or document
sections; an anchor records the node's path and name rather than its line, so it survives
rebuilds, and recall reports an anchor whose file or name has gone as stale.

Everything here reads the graph JSON directly (no LlamaIndex import), so hooks start quickly.
"""

import hashlib
import json
import os
import re
import subprocess
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from .explore import LABEL_ORDER, GraphIndex
from .graph import STRUCTURE
from .ontology import find_rules, outline

GRAPH_CANDIDATES = ("docs/k-graph/knowledge-graph.json", "knowledge-graph.json", ".k-graph/knowledge-graph.json")
NOTES = ".k-graph/memory.jsonl"
CONTAINERS = {"file", "document"}
# Worst first: how a note is summarized when its anchors differ.
STATES = ("gone", "changed", "unstamped", "moved", "current", "unverified")
CHECK_LIMIT = 500  # anchors checked per session-start summary, so a hook stays fast
WORDS = re.compile(r"[A-Za-z0-9_][\w.\-/]*")
STOPWORDS = {
    "a", "about", "all", "an", "and", "any", "are", "as", "at", "be", "but", "by", "can", "do", "does",
    "for", "from", "has", "have", "how", "i", "if", "in", "into", "is", "it", "its", "me", "my", "no",
    "not", "of", "on", "or", "our", "please", "so", "that", "the", "their", "then", "there", "this",
    "to", "up", "we", "what", "when", "where", "which", "why", "will", "with", "you", "your",
}


class MemoryBankError(Exception):
    """A request the memory bank cannot answer; the message says what to do instead."""


def compact(name):
    """Letters and digits only, lowercase: RollDice, roll_dice and "roll dice" become "rolldice"."""
    return re.sub(r"[^0-9a-z]", "", name.lower())


def find_graph(repository):
    """The first graph found at one of the usual places in the repository, or None."""
    for candidate in GRAPH_CANDIDATES:
        if (repository / candidate).is_file():
            return repository / candidate
    return None


def tokens(text):
    """Search words: lowercase, no stopwords, at least two characters."""
    return [word for word in (w.lower().strip("./-") for w in WORDS.findall(text))
            if len(word) > 1 and word not in STOPWORDS]


def age(seconds):
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {unit}{'s' if count != 1 else ''}"
    return "moments"


class MemoryBank:
    """The graph and notes for one repository. The graph is reloaded when its file changes."""

    def __init__(self, repository, graph=None, notes=None):
        self.repository = Path(repository).resolve()
        if not self.repository.is_dir():
            raise MemoryBankError(f"Not a directory: {self.repository}")
        self.graph_path = Path(graph).resolve() if graph else (
            find_graph(self.repository) or self.repository / GRAPH_CANDIDATES[-1])
        self.notes_path = Path(notes).resolve() if notes else self.repository / NOTES
        self._index = None
        self._stamp = None
        self._source = {}

    # ---------- graph access ----------

    @property
    def index(self):
        try:
            stat = self.graph_path.stat()
        except OSError:
            raise MemoryBankError(
                f"No knowledge graph at {self.graph_path}. Build one with the rebuild tool, or run "
                f"k-graph {self.repository} --output {self.graph_path}") from None
        rules = find_rules(self.repository)
        try:  # editing, adding or moving the ontology rules regroups the graph too
            rules_stat = rules.stat() if rules else None
        except OSError:
            rules_stat = None
        rules_stamp = (rules, rules_stat.st_mtime_ns, rules_stat.st_size) if rules_stat else None
        stamp = (stat.st_mtime_ns, stat.st_size, rules_stamp)
        if stamp != self._stamp:
            try:
                self._index = GraphIndex(self.graph_path, self.repository)
            except ValueError as error:  # a rules file line it cannot read
                raise MemoryBankError(str(error)) from None
            self._by_path, self._by_name, self._by_member = defaultdict(list), defaultdict(list), defaultdict(list)
            for node_id, node in self._index.nodes.items():
                props = node["properties"]
                self._by_path[props["path"]].append(node_id)
                self._by_name[compact(props.get("name") or props.get("title") or "")].append(node_id)
            # A method or function no document refers to is not a node: its name finds what holds it.
            for node_id, node in self._index.nodes.items():
                for member in filter(None, (node["properties"].get("members") or "").split("; ")):
                    if not self._by_name.get(compact(member)):
                        self._by_member[compact(member)].append(node_id)
            self._stamp = stamp
        return self._index

    def relative(self, path):
        """A repository-relative POSIX path for a path given in any form, or None if outside."""
        path = path.strip().strip("\"'").replace("\\", "/")
        if not path:
            return None
        candidate = Path(path)
        if candidate.is_absolute() or candidate.drive or path.startswith("/"):
            try:
                return candidate.resolve().relative_to(self.repository).as_posix()
            except (ValueError, OSError):
                return None
        # A relative path must stay inside the repository: "../x" is not a repository path.
        if not (self.repository / path).resolve().is_relative_to(self.repository):
            return None
        return PurePosixPath(path.removeprefix("./")).as_posix()

    def resolve(self, ref):
        """A node ID for a reference: a node ID, a path, path:line, or a unique name or title."""
        index = self.index
        ref = ref.strip()
        if ref in index.nodes:
            return ref
        line = None
        match = re.fullmatch(r"(.+?):(\d+)(?:-\d+)?", ref)
        path = self.relative(match.group(1) if match else ref)
        if match:
            line = int(match.group(2))
        if path is not None:
            file_id = f"file:{quote(path, safe='/')}"
            if file_id in index.nodes:
                if line is None:
                    return file_id
                inside = [node_id for node_id in self._by_path[path]
                          if index.nodes[node_id]["label"] not in CONTAINERS
                          and index.nodes[node_id]["properties"]["start_line"] <= line
                          <= index.nodes[node_id]["properties"]["end_line"]]
                return min(inside, key=lambda node_id: self._span(node_id), default=file_id)
        named = (self._by_name.get(compact(ref)) or self._by_member.get(compact(ref), [])) if compact(ref) else []
        if len(named) == 1:
            return named[0]
        if named:
            # The most-referenced of several same-named nodes; the caller sees the others in search.
            return max(named, key=lambda node_id: (index.weights[node_id], -LABEL_ORDER.get(index.nodes[node_id]["label"], 9)))
        return None

    def _span(self, node_id):
        props = self.index.nodes[node_id]["properties"]
        return props["end_line"] - props["start_line"]

    def _require(self, ref):
        node_id = self.resolve(ref)
        if node_id is None:
            raise MemoryBankError(f"Nothing in the graph matches {ref!r}. Try the search tool.")
        return node_id

    def describe(self, node_id, with_id=True):
        """One line for a node: title, type, location, references and (optionally) its ID."""
        summary = self.index.summary(node_id)
        lines = "" if not summary["start_line"] else (
            f":{summary['start_line']}" if summary["start_line"] == summary["end_line"]
            else f":{summary['start_line']}-{summary['end_line']}")
        refs = f" · {summary['degree']} refs" if summary["degree"] else ""
        ident = f" · id: {node_id}" if with_id else ""
        return f"{summary['title']} [{summary.get('type', summary['label'])}] {summary['path']}{lines}{refs}{ident}"

    def freshness(self):
        """How the graph compares with the files: its age, and files changed or deleted since."""
        index = self.index
        built = self.graph_path.stat().st_mtime
        changed = []
        for path in sorted(index.paths):
            try:
                if (self.repository / path).stat().st_mtime > built:
                    changed.append(path)
            except OSError:
                pass
        return {"age": time.time() - built, "changed": changed, "missing": index.missing_files}

    def head_commit(self):
        try:
            result = subprocess.run(["git", "-C", str(self.repository), "rev-parse", "HEAD"],
                                    capture_output=True, check=False, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout.decode().strip() if result.returncode == 0 else None

    def receipt_line(self):
        """Where the graph came from, from its build receipt: '' when there is nothing to say."""
        receipt = self.index.receipt
        if not receipt:
            return "no build receipt: rebuild to add one"
        git = receipt.get("git")
        if not git:
            return ""
        line = f"built from commit {git['commit'][:7]}" + (" with uncommitted changes" if git["dirty"] else "")
        head = self.head_commit()
        if head and head != git["commit"]:
            line += f"; the repository is now at {head[:7]}"
        return line

    def unresolved(self, name):
        """{kind: files} if a term was too widely defined for documents to link to it, else None."""
        return ((self.index.receipt.get("ambiguous") or {}).get("terms") or {}).get(compact(name))

    def unresolved_line(self, name):
        kinds = self.unresolved(name)
        if not kinds:
            return ""
        limit = self.index.receipt.get("options", {}).get("max_target_files")
        return (f"Not linked from documents: {name!r} is defined in {max(kinds.values())} files"
                + (f", over the limit of {limit}" if limit else "")
                + ", so documents that mention it were not linked to it. Search for the name to find them.")

    def freshness_line(self):
        fresh = self.freshness()
        parts = [f"graph built {age(fresh['age'])} ago"]
        if self.receipt_line():
            parts.append(self.receipt_line())
        if fresh["changed"]:
            parts.append(f"{len(fresh['changed'])} files changed since (e.g. {fresh['changed'][0]})")
        if fresh["missing"]:
            parts.append(f"{len(fresh['missing'])} files deleted or moved")
        if fresh["changed"] or fresh["missing"]:
            parts.append("call rebuild to refresh it")
        return "; ".join(parts)

    # ---------- tools ----------

    def overview(self):
        index = self.index
        stats = index.stats()
        notes = self.notes()
        tags = sorted({tag for note in notes for tag in note.get("tags", [])})
        top = sorted(index.nodes, key=lambda node_id: -index.weights[node_id])
        docs = [node_id for node_id in top if index.categories[node_id] == "doc"][:8]
        code = [node_id for node_id in top if index.categories[node_id] in ("code", "data")][:8]
        drift = self.drift_line()
        lines = [
            f"Knowledge graph of {self.repository.name}: {stats['nodes']:,} nodes, {stats['edges']:,} edges "
            f"({self.freshness_line()}).",
            f"Notes: {len(notes)} saved" + (f"; tags: {', '.join(tags)}" if tags else "") + ".",
            *([drift] if drift else []),
            *([f"Not linked: {total} terms are defined in too many files for documents to link to them "
               f"(k-graph <repository> --output <graph> --unresolved lists them)."] if (total := (index.receipt.get("ambiguous") or {}).get("total")) else []),
            "",
            "Ontology (domain › sub-domain: commonest types). Drill in with the ontology tool:",
            outline(index.ontology),
            "",
            "Most-referenced documentation:",
            *(f"- {self.describe(node_id)}" for node_id in docs),
            "",
            "Most-referenced code and data:",
            *(f"- {self.describe(node_id)}" for node_id in code),
        ]
        return "\n".join(lines)

    def search(self, query, type=None, domain=None, limit=15):
        index = self.index
        words = tokens(query)
        if not words:
            raise MemoryBankError("Give search words: a name, a path fragment or a phrase.")
        whole = compact(query)
        domain = (domain or "").lower()
        scored = []
        for node_id, node in index.nodes.items():
            props = node["properties"]
            if type and type.lower() not in (index.types[node_id].lower(), node["label"]):
                continue
            if domain:
                place = index.ontology.place(node_id)
                if not place or domain not in index.ontology.items[place[0]]["name"].lower():
                    continue
            name = (props.get("name") or props.get("title") or "").lower()
            path = props["path"].lower()
            text = props.get("text", "").lower()
            exact = compact(name) == whole
            if not exact and not all(word in name or word in path or word in text for word in words):
                continue
            score = (100 if exact else 0) + sum(10 * (word in name) + 4 * (word in path) + (word in text)
                                                 for word in words)
            scored.append((-score, -index.weights[node_id], LABEL_ORDER.get(node["label"], 9), node_id))
        scored.sort()
        lines = [f"{len(scored):,} nodes match {query!r}" + (f" (first {limit})" if len(scored) > limit else "") + ":"]
        for *_, node_id in scored[:limit]:
            lines.append(f"- {self.describe(node_id)}")
            text = index.nodes[node_id]["properties"].get("text")
            if text:
                lines.append(f"  {snippet(text, words)}")
        if self.unresolved_line(query):
            lines.append(self.unresolved_line(query))
        notes = self.recall_notes(query, limit=3)
        if notes:
            lines += ["", "Saved notes that match:", *(self.format_note(note) for note in notes)]
        return "\n".join(lines)

    def node(self, ref, source=True, limit=20):
        index = self.index
        node_id = self._require(ref)
        node = index.node(node_id)
        props = node["properties"]
        lines = [self.describe(node_id)]
        if node["ontology"]:
            lines.append("Ontology: " + " › ".join(item["name"] for item in node["ontology"]))
        if node["label"] == "asset":
            lines.append(f"Asset, {props.get('bytes', 0):,} bytes; content is not read.")
        elif source and node["label"] not in CONTAINERS:
            lines += ["", *self.source_lines(props["path"], props["start_line"], props["end_line"], props.get("text"))]
        if node["label"] in ("symbol", "data_key") and self.unresolved_line(props.get("name", "")):
            lines += ["", self.unresolved_line(props["name"])]
        groups = [
            ("Mentions", node["outgoing"], "mentions"), ("Mentioned by", node["incoming"], "mentions"),
            ("Links to", node["outgoing"], "links_to"), ("Linked from", node["incoming"], "links_to"),
            ("Has value", node["outgoing"], "has_value"), ("Shared by", node["incoming"], "has_value"),
            ("Implements", node["outgoing"], "implements"), ("Implemented by", node["incoming"], "implements"),
            ("Contains", node["outgoing"], "contains"), ("Contained in", node["incoming"], "contains"),
        ]
        for title, edges, label in groups:
            edges = [edge for edge in edges if edge["label"] == label]
            if not edges:
                continue
            lines += ["", f"{title} ({len(edges)}):"]
            for edge in edges[:limit if label not in STRUCTURE else limit * 3]:
                lines.append(f"- {self.describe(edge['node']['id'])}{evidence(edge)}")
            shown = limit if label not in STRUCTURE else limit * 3
            if len(edges) > shown:
                lines.append(f"- ... and {len(edges) - shown} more")
        notes = self.notes_about([props["path"]])
        if notes:
            lines += ["", "Notes about this:", *(self.format_note(note) for note in notes)]
        return "\n".join(lines)

    def source_lines(self, path, start, end, fallback=None, most=80):
        lines = self.index.lines(path)
        if lines is None and fallback:
            lines = [""] * (start - 1) + fallback.splitlines()
        if lines is None or not start:
            return ["(source unavailable)"]
        last = min(end, start + most - 1, len(lines))
        out = [f"{path}:{start}-{end}"] + [f"{number:>5}  {lines[number - 1]}" for number in range(start, last + 1)]
        if last < end:
            out.append(f"  ... {end - last} more lines")
        return out

    def related(self, ref, limit=40):
        """What documents say about a file, folder or symbol, and what a document refers to."""
        index = self.index
        path = self.relative(ref)
        if path is not None and f"file:{quote(path, safe='/')}" in index.nodes:
            scope, title = set(self._by_path[path]), path
        elif path is not None and any(p.startswith(path.rstrip("/") + "/") for p in index.paths):
            prefix = path.rstrip("/") + "/"
            scope = {node_id for p in index.paths if p.startswith(prefix) for node_id in self._by_path[p]}
            title = prefix
        else:
            node_id = self._require(ref)
            props = index.nodes[node_id]["properties"]
            # A symbol or section, with what it encloses.
            scope = {other for other in self._by_path[props["path"]]
                     if index.nodes[other]["label"] not in CONTAINERS
                     and props["start_line"] <= index.nodes[other]["properties"]["start_line"] <= props["end_line"]}
            scope.add(node_id)
            title = self.describe(node_id, with_id=False)
        incoming, outgoing = defaultdict(list), defaultdict(list)
        for node_id in scope:
            for edge in index.incoming[node_id]:
                if edge["label"] not in STRUCTURE and edge["source_id"] not in scope:
                    incoming[edge["source_id"]].append(edge)
            for edge in index.outgoing[node_id]:
                if edge["label"] not in STRUCTURE and edge["target_id"] not in scope:
                    outgoing[edge["target_id"]].append(edge)
        lines = [f"Related to {title}:"]
        lines += self._grouped("Described or referenced by", incoming, "source_id", limit)
        lines += self._grouped("Refers to", outgoing, "target_id", limit)
        if not incoming and not outgoing:
            lines.append("No documents link to or mention it, and it refers to nothing in the graph.")
        paths = sorted({index.nodes[node_id]["properties"]["path"] for node_id in scope})
        notes = self.notes_about(paths)
        if notes:
            lines += ["", "Notes:", *(self.format_note(note) for note in notes)]
        return "\n".join(lines)

    def _grouped(self, heading, by_node, side, limit):
        """Edges grouped by the file of the node at the other end, most connected files first."""
        if not by_node:
            return []
        index = self.index
        by_file = defaultdict(list)
        for other, edges in by_node.items():
            by_file[index.nodes[other]["properties"]["path"]].append((other, edges))
        lines = ["", f"{heading} ({len(by_node)} nodes in {len(by_file)} files):"]
        shown = 0
        for path, entries in sorted(by_file.items(), key=lambda item: (-len(item[1]), item[0])):
            if shown >= limit:
                lines.append(f"- ... and {len(by_file) - shown} more files")
                break
            shown += 1
            lines.append(f"- {path}")
            for other, edges in sorted(entries, key=lambda e: index.nodes[e[0]]["properties"]["start_line"])[:8]:
                terms = sorted({edge["properties"].get("text", "").strip() for edge in edges} - {""})
                summary = index.summary(other)
                label = summary["title"] if index.nodes[other]["label"] != "file" else "(whole file)"
                at = f":{summary['start_line']}" if summary["start_line"] else ""
                lines.append(f"  - {label}{at}" + (f" — {', '.join(terms[:5])}" if terms else "")
                             + f" · id: {other}")
            if len(entries) > 8:
                lines.append(f"  - ... and {len(entries) - 8} more")
        return lines

    def ontology(self, scope=None, limit=30):
        index = self.index
        ontology = index.ontology
        if scope:
            item = ontology.items.get(scope) or next(
                (i for i in ontology.items.values() if i["level"] in ("domain", "subdomain") and i["name"].lower() == scope.lower()), None)
            if item is None:
                raise MemoryBankError(f"No domain or sub-domain {scope!r}. Call ontology with no scope to list them.")
        else:
            item = None
        if item is None:
            lines = ["Domains (open one with ontology scope=<id>):"]
            children = ontology.roots
        else:
            chain = " › ".join(i["name"] for i in ontology.lineage(item["id"]))
            lines = [f"{chain} [{item['level']}] · {item['count']:,} nodes" + (f" · {item['path']}" if item["path"] else "")]
            children = item["children"]
        if item is not None and not item["children"]:  # a sub-domain with no subjects, or an innermost subject
            members = sorted(ontology.members(item["id"]), key=lambda node_id: (-index.weights[node_id], node_id))
            lines.append(f"Most-referenced nodes in {item['name']}:")
            lines += [f"- {self.describe(node_id)}" for node_id in members[:limit]]
            if len(members) > limit:
                lines.append(f"- ... and {len(members) - limit} more (use search to find one by name)")
            return "\n".join(lines)
        for child_id in children:
            child = ontology.items[child_id]
            if child["level"] == "subdomain":  # what it mostly holds, to tell sub-domains apart
                held = sorted(ontology.kinds[child_id].items(), key=lambda pair: (-pair[1], pair[0]))[:4]
                kinds = ", ".join(f"{count:,} {kind}" for kind, count in held)
            else:  # a domain's sub-domains, or a subject's own subjects
                kinds = ", ".join(f"{ontology.items[c]['count']:,} {ontology.items[c]['name']}"
                                  for c in child["children"][:4])
            lines.append(f"- {child['name']} ({child['count']:,}{': ' + kinds if kinds else ''}) · id: {child_id}")
        return "\n".join(lines)

    # ---------- notes ----------

    def notes(self):
        try:
            text = self.notes_path.read_text(encoding="utf-8")
        except OSError:
            return []
        notes = []
        for line in text.splitlines():
            try:
                note = json.loads(line)
            except ValueError:
                continue
            if isinstance(note, dict) and note.get("id") and note.get("text"):
                notes.append(note)
        return notes

    def remember(self, text, about=(), tags=()):
        # Clients do not always enforce the schema: one string is one anchor or tag, not letters.
        about = [about] if isinstance(about, str) else about
        tags = [tags] if isinstance(tags, str) else tags
        text = text.strip()
        if not text:
            raise MemoryBankError("A note needs text.")
        anchors, unknown = [], []
        for ref in about or ():
            anchor = self.anchor(ref)
            (anchors.append(anchor) if anchor else unknown.append(ref))
        if unknown:
            raise MemoryBankError(f"Not saved: nothing in the graph or repository matches {', '.join(map(repr, unknown))}. "
                               "Anchor notes to paths, path:line, node IDs or names from search.")
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        note = {"id": "note-" + hashlib.sha1(f"{created}\n{text}".encode()).hexdigest()[:10], "text": text,
                "tags": sorted({tag.strip().lower() for tag in tags or () if tag.strip()}),
                "about": anchors, "created": created}
        self.notes_path.parent.mkdir(parents=True, exist_ok=True)
        with self.notes_path.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(note, ensure_ascii=False) + "\n")
        return "Saved " + self.format_note(note).lstrip("- ")

    def anchor(self, ref):
        """Where a note points: a node's path, label and name (not its line, which moves)."""
        try:
            node_id = self.resolve(ref)
        except MemoryBankError:  # no graph yet: a note can still point at a path
            node_id = None
        if node_id is None:
            path = self.relative(ref)
            if path and (self.repository / path).exists():
                return {"path": path, "label": "path"}
            return None
        node = self.index.nodes[node_id]
        props = node["properties"]
        anchor = {"path": props["path"], "label": node["label"], "line": props["start_line"]}
        if node["label"] not in CONTAINERS | {"asset"}:
            anchor["name"] = props.get("name") or props.get("title")
            stamp = self.code_hash(props["path"], props["start_line"], props["end_line"])
            if stamp:
                anchor["hash"] = stamp
        return anchor

    def code_hash(self, path, start, end):
        """A short hash of the lines start..end of a file as they are now, ignoring indentation and
        blank lines, so moving or re-indenting code does not change it. None if unreadable."""
        file = self.repository / path
        try:
            stat = file.stat()
            key = (stat.st_mtime_ns, stat.st_size)
            if self._source.get(path, (None,))[0] != key:
                text = file.read_text(encoding="utf-8")
                self._source[path] = (key, text.splitlines())
        except (OSError, UnicodeDecodeError):
            return None
        lines = self._source[path][1][max(start, 1) - 1:end]
        body = "\n".join(line.strip() for line in lines if line.strip())
        return hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]

    def _candidates(self, anchor):
        """Nodes in the anchor's file with its label and name, from the current graph."""
        index = self.index
        return [node_id for node_id in self._by_path.get(anchor["path"], ())
                if index.nodes[node_id]["label"] == anchor["label"]
                and (index.nodes[node_id]["properties"].get("name") or index.nodes[node_id]["properties"].get("title"))
                == anchor["name"]]

    def _nearest(self, node_ids, line):
        nodes = self.index.nodes
        return min(node_ids, key=lambda node_id: abs(nodes[node_id]["properties"]["start_line"] - line))

    def anchor_state(self, anchor):
        """(state, description) for an anchor against the current graph and files.

        States: current (same code, same place); moved (same code, other line); changed (the name
        is there but its code differs from when the note was saved); gone (file or name missing);
        unstamped (saved without a code hash: only the name is checked); unverified (no graph).
        Anchors on a whole file or asset only record that it exists.
        """
        path = anchor["path"]
        if anchor.get("name") is None:
            if (self.repository / path).exists():
                return "current", path
            return "gone", f"{path} (stale: no longer exists)"
        try:
            index = self.index
        except MemoryBankError:
            exists = (self.repository / path).exists()
            return ("unverified" if exists else "gone"), \
                f"{anchor['name']} in {path} ({'unverified: no graph' if exists else 'stale: the file no longer exists'})"
        same = self._candidates(anchor)
        if not same:
            if not (self.repository / path).exists():
                return "gone", f"{anchor['name']} in {path} (stale: the file no longer exists)"
            return "gone", f"{anchor['name']} in {path} (stale: no {anchor['label']} by that name there now)"
        line = anchor.get("line", 0)
        stored = anchor.get("hash")
        if stored is None:
            best = self._nearest(same, line)
            return "unstamped", f"{anchor['name']} at {path}:{index.nodes[best]['properties']['start_line']}"
        same_code = [node_id for node_id in same
                     if self.code_hash(path, index.nodes[node_id]["properties"]["start_line"],
                                       index.nodes[node_id]["properties"]["end_line"]) == stored]
        best = self._nearest(same_code or same, line)
        where = f"{anchor['name']} at {path}:{index.nodes[best]['properties']['start_line']}"
        if not same_code:
            return "changed", f"{where} (changed since this note was saved)"
        return ("current" if index.nodes[best]["properties"]["start_line"] == line else "moved"), where

    def format_note(self, note):
        anchors = [self.anchor_state(anchor) for anchor in note.get("about", [])]
        states = {state for state, _ in anchors}
        about = f" · about: {'; '.join(text for _, text in anchors)}" if anchors else ""
        tags = f" · tags: {', '.join(note['tags'])}" if note.get("tags") else ""
        flags = []
        if "gone" in states:
            flags.append("an anchor is stale")
        if "changed" in states:
            flags.append("the code it is about has changed since the note was saved; once checked, call reaffirm")
        flag = f" · ⚠ check before relying on it: {'; '.join(flags)}" if flags else ""
        return f"- [{note['id']}, {note.get('created', '')[:10]}] {note['text']}{about}{tags}{flag}"

    def note_state(self, note, budget=None):
        """The worst anchor state of a note (see STATES), 'current' if it has no anchors."""
        found = {self.anchor_state(anchor)[0] for anchor in note.get("about", [])[:budget]}
        return next((state for state in STATES if state in found), "current")

    def check_notes(self, limit=CHECK_LIMIT):
        """Count notes by state, newest first, stopping after `limit` anchors: (counts, attention
        IDs). Attention lists notes whose code changed or is gone."""
        counts, attention, budget = Counter(), [], limit
        for note in reversed(self.notes()):
            if budget <= 0:
                break
            budget -= len(note.get("about", []))
            state = self.note_state(note)
            counts[state] += 1
            if state in ("gone", "changed"):
                attention.append(note["id"])
        return counts, attention

    def drift_line(self):
        """One line on notes needing a look, or '' when every checked note is fine."""
        try:
            counts, attention = self.check_notes()
        except MemoryBankError:
            return ""
        if not attention:
            return ""
        parts = [f"{counts[state]} {state}" for state in ("changed", "gone") if counts[state]]
        shown = ", ".join(attention[:3]) + (f" and {len(attention) - 3} more" if len(attention) > 3 else "")
        return f"{len(attention)} notes need a look ({', '.join(parts)}): {shown}."

    def _update_note(self, note_id, change):
        """Rewrite one note through change(note) -> bool, keeping every other line as it is."""
        try:
            lines = self.notes_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        found = changed = False
        for number, line in enumerate(lines):
            try:
                note = json.loads(line)
            except ValueError:
                continue
            if isinstance(note, dict) and note.get("id") == note_id:
                found = True
                if change(note):
                    lines[number], changed = json.dumps(note, ensure_ascii=False), True
        if not found:
            raise MemoryBankError(f"No note {note_id!r}.")
        if changed:
            temporary = self.notes_path.with_suffix(".tmp")
            temporary.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="\n")
            os.replace(temporary, self.notes_path)
        return changed

    def _restamp(self, note, states):
        """Re-record hash and line on the note's named anchors that are in `states`; returns how many."""
        count = 0
        for anchor in note.get("about", []):
            if anchor.get("name") is None or self.anchor_state(anchor)[0] not in states:
                continue
            node_id = self._nearest(self._candidates(anchor), anchor.get("line", 0))
            props = self.index.nodes[node_id]["properties"]
            stamp = self.code_hash(props["path"], props["start_line"], props["end_line"])
            if stamp:
                anchor["hash"], anchor["line"] = stamp, props["start_line"]
                count += 1
        return count

    def reaffirm(self, note_id):
        """Record that a note still holds for the code it is about as it is now. Call this only after
        checking the note against that code. The note's text is never changed."""
        counts = []

        def change(note):
            counts.append(self._restamp(note, ("changed", "unstamped")))
            if counts[-1]:
                note["reaffirmed"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            return bool(counts[-1])

        self.index  # noqa: B018 - raises with advice when there is no graph
        self._update_note(note_id, change)
        note = next(note for note in self.notes() if note["id"] == note_id)
        gone = [text for state, text in map(self.anchor_state, note.get("about", [])) if state == "gone"]
        message = (f"Reaffirmed {note_id}: re-stamped {counts[0]} anchor(s) to the current code."
                   if counts[0] else f"{note_id} needed no re-stamping.")
        if gone:
            message += (" Anchors that no longer exist cannot be reaffirmed: " + "; ".join(gone)
                        + ". Forget the note and save it again about the new code.")
        return message

    def stamp(self):
        """Backfill code hashes on notes saved without them, trusting the code as it is now. A note
        whose code has changed since it was stamped is never touched: check it, then reaffirm."""
        stamped, lost = [], []
        for note in self.notes():
            count = []

            def change(target, count=count):
                count.append(self._restamp(target, ("unstamped",)))
                return count[-1] > 0

            self._update_note(note["id"], change)
            if count[0]:
                stamped.append(note["id"])
            if any(state == "gone" for state, _ in map(self.anchor_state, note.get("about", []))):
                lost.append(note["id"])
        message = f"Stamped {len(stamped)} notes."
        if lost:
            message += f" {len(lost)} notes point at code that no longer exists: {', '.join(lost)}."
        return message

    def notes_about(self, paths):
        """Notes anchored to any of the paths, or under a folder among them."""
        paths = set(paths)
        result = []
        for note in self.notes():
            for anchor in note.get("about", []):
                if anchor["path"] in paths or any(anchor["path"].startswith(p.rstrip("/") + "/") for p in paths):
                    result.append(note)
                    break
        return result

    def recall_notes(self, query="", about=None, limit=10):
        notes = self.notes()
        if about:
            path = self.relative(about)
            node_id = self.resolve(about)
            paths = {path} if path else set()
            if node_id:
                paths.add(self.index.nodes[node_id]["properties"]["path"])
            anchored = {note["id"] for note in self.notes_about(paths)}
            notes = [note for note in notes if note["id"] in anchored]
        words = tokens(query)
        if not words:
            return notes[-limit:][::-1]
        scored = []
        for order, note in enumerate(notes):
            haystack = " ".join([note["text"], *note.get("tags", []),
                                 *(f"{a['path']} {a.get('name') or ''}" for a in note.get("about", []))]).lower()
            hits = sum(word in haystack for word in words)
            if hits:
                scored.append((-hits, -order, note))
        scored.sort(key=lambda item: item[:2])
        return [note for *_, note in scored[:limit]]

    def recall(self, query="", about=None, limit=10):
        notes = self.recall_notes(query, about, limit)
        if not notes:
            total = len(self.notes())
            return f"No saved notes match ({total} saved in {self.notes_path})."
        return "\n".join([f"{len(notes)} notes:", *(self.format_note(note) for note in notes)])

    def forget(self, note_id):
        try:
            lines = self.notes_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []

        def is_target(line):
            try:
                note = json.loads(line)
            except ValueError:
                return False
            return isinstance(note, dict) and note.get("id") == note_id

        # Keep every other line as it is, including any a person edited into invalid JSON.
        keep = [line for line in lines if not is_target(line)]
        if len(keep) == len(lines):
            raise MemoryBankError(f"No note {note_id!r}.")
        temporary = self.notes_path.with_suffix(".tmp")
        temporary.write_text("".join(line + "\n" for line in keep), encoding="utf-8", newline="\n")
        os.replace(temporary, self.notes_path)
        return f"Forgot {note_id}; {len(self.notes())} notes left."

    # ---------- maintenance and hooks ----------

    def rebuild(self):
        """Regenerate the graph from the repository (honouring its .kgraphignore)."""
        from .graph import generate, save  # LlamaIndex and tree-sitter load only when needed

        started = time.time()
        store, report = generate(self.repository, self.graph_path)
        save(store, self.graph_path, report.receipt)
        index = self.index
        return (f"Rebuilt {self.graph_path} in {time.time() - started:.0f}s: {len(index.nodes):,} nodes, "
                f"{len(index.edges):,} edges; {len(report.ambiguous_terms)} terms too ambiguous to link.")

    def context(self, prompt, nodes=6, notes=3):
        """A few lines of graph context and notes for a prompt; empty if nothing is relevant."""
        index = self.index
        found = []
        for term in candidate_terms(prompt):
            node_id = self.resolve(term) if not term.isdigit() else None
            if node_id and node_id not in found and index.nodes[node_id]["label"] != "section":
                found.append(node_id)
            if len(found) >= nodes:
                break
        lines = []
        for node_id in found:
            docs = sorted({edge["properties"]["path"] for edge in index.incoming[node_id]
                           if edge["label"] in ("mentions", "links_to")})
            described = f"; described in {', '.join(docs[:3])}" + (f" and {len(docs) - 3} more" if len(docs) > 3 else "") if docs else ""
            lines.append(f"- {self.describe(node_id)}{described}")
        paths = {index.nodes[node_id]["properties"]["path"] for node_id in found}
        matched = {note["id"]: note for note in self.notes_about(paths)}
        for note in self.recall_notes(prompt, limit=notes):
            matched.setdefault(note["id"], note)
        out = []
        if lines:
            out += ["Knowledge graph matches for names in this prompt:", *lines]
        if matched:
            out += ["Saved notes that may apply:", *(self.format_note(note) for note in list(matched.values())[:notes + 2])]
        if out:
            out.append("(k-graph memory: use its search, node and related tools for more; save lasting lessons with remember.)")
        return "\n".join(out)

    def session_context(self):
        index = self.index
        notes = self.notes()
        domains = ", ".join(f"{index.ontology.items[d]['name']} ({index.ontology.items[d]['count']:,})"
                            for d in index.ontology.roots)
        drift = self.drift_line()
        return (f"k-graph memory for {self.repository.name}: a knowledge graph of {len(index.nodes):,} nodes linking "
                f"docs to the code and data they name ({self.freshness_line()}), and {len(notes)} saved notes"
                f"{'; ' + drift if drift else '.'} "
                f"Domains: {domains}. Before changing a file, call the k-graph related tool on it to find the "
                f"documents that describe it and notes about it; save lasting lessons with remember.")


def snippet(text, words, width=110):
    lower = text.lower()
    hits = [lower.find(word) for word in words if word in lower]
    start = max(0, min(hits) - 30) if hits else 0
    piece = " ".join(text[start:start + width].split())
    return f"“{'…' if start else ''}{piece}{'…' if start + width < len(text) else ''}”"


def evidence(edge):
    props = edge["evidence"]
    if not props.get("text"):
        return ""
    check = "" if "verified" not in props else " ✓" if props["verified"] else " ✗ stale"
    match = f", {props['match']}" if props.get("match") else ""
    return f" — “{props['text']}” at {props['path']}:{props['line']}{match}{check}"


def candidate_terms(prompt):
    """Names in a prompt worth looking up: code spans, paths, and identifiers that are not prose."""
    terms = re.findall(r"`([^`\n]{2,80})`", prompt)
    for word in re.findall(r"[A-Za-z_][\w.\-/\\]*[\w]", prompt):
        if ("/" in word or "\\" in word or "_" in word or "." in word.strip(".")
                or re.search(r"[a-z][A-Z]", word) or re.fullmatch(r"[A-Z][a-z]+[A-Z]\w*", word)):
            terms.append(word)
    seen, result = set(), []
    for term in terms:
        term = term.strip().rstrip(".,;:")
        if len(compact(term)) >= 4 and term.lower() not in seen:
            seen.add(term.lower())
            result.append(term)
    return result
