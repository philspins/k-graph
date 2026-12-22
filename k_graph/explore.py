"""A small local web app for exploring a k-graph knowledge graph."""

import argparse
import json
import sys
import webbrowser
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from .graph import STRUCTURE
from .ontology import LEVELS, RULES_PATH, Ontology, category, find_rules, load_rules, node_type

LABEL_ORDER = {"concept": 0, "section": 0, "symbol": 1, "data_record": 2, "data_key": 3, "document": 4, "file": 5, "asset": 6}
CATEGORIES = ("doc", "code", "data", "asset")
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
          ".webp": "image/webp", ".svg": "image/svg+xml", ".bmp": "image/bmp"}
STATIC = {"force-graph.min.js": "text/javascript; charset=utf-8"}


class GraphIndex:
    """Read-only lookups over a persisted SimplePropertyGraphStore JSON file."""

    def __init__(self, graph_path, repository=None, rules=None):
        data = json.loads(Path(graph_path).read_text(encoding="utf-8"))
        self.nodes = data.get("nodes", {})
        self.edges = list(data.get("relations", {}).values())
        self.receipt = data.get("receipt") or {}  # how the graph was built; {} for older graphs
        self.repository = Path(repository).resolve() if repository else None
        # Concept names for the ontology: the given rules file, else the repository's own.
        if rules is None and self.repository:
            rules = find_rules(self.repository)
        self.rules_path = Path(rules) if rules else None
        self.rules = load_rules(self.rules_path) if self.rules_path else []
        self.outgoing = defaultdict(list)
        self.incoming = defaultdict(list)
        for edge in self.edges:
            self.outgoing[edge["source_id"]].append(edge)
            self.incoming[edge["target_id"]].append(edge)
        self.paths = {node["properties"]["path"] for node in self.nodes.values()}
        self.weights = Counter()  # references: mentions and links, not contains
        for edge in self.edges:
            if edge["label"] not in STRUCTURE:
                self.weights[edge["source_id"]] += 1
                self.weights[edge["target_id"]] += 1
        self.categories = {node_id: category(node) for node_id, node in self.nodes.items()}
        self.types = {node_id: node_type(node) for node_id, node in self.nodes.items()}
        self._ontology = None
        self._lines = {}
        # A graph explored against the wrong --repository looks plausible but shows the wrong files.
        self.missing_files = sorted(
            path for path in self.paths
            if self.repository and not (self.repository / path).is_file()
        )

    def stats(self):
        mentions = [edge for edge in self.edges if edge["label"] == "mentions"]
        return {
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "node_labels": Counter(node["label"] for node in self.nodes.values()),
            "categories": Counter(self.categories.values()),
            "edge_labels": Counter(edge["label"] for edge in self.edges),
            "match_kinds": Counter(edge["properties"].get("match", "unknown") for edge in mentions),
            "repository": self.repository is not None,
            "rules": str(self.rules_path) if self.rules_path else None,
            "files": len(self.paths),
            "missing_files": len(self.missing_files),
        }

    def summary(self, node_id):
        node = self.nodes.get(node_id)
        if node is None:
            return {"id": node_id, "label": "missing", "title": node_id, "path": ""}
        props = node["properties"]
        title = props.get("name") or props.get("title") or props["path"].rsplit("/", 1)[-1]
        return {
            "id": node_id, "label": node["label"], "category": self.categories[node_id],
            "title": title, "path": props["path"], "type": self.types[node_id],
            "start_line": props["start_line"], "end_line": props["end_line"],
            "degree": self._degree(node_id),
            # An image, or a code file a type stands for: shown on details pages, not in the graph.
            **({"attached": True} if node_id in self.ontology.attached else {}),
        }

    def _held(self, node_id, shown=3):
        """What a node holds, for the neighbourhood graph: the names of the first few and how many."""
        if node_id not in self.nodes:
            return {}
        names = [self.summary(edge["target_id"])["title"] for edge in self.outgoing[node_id]
                 if edge["label"] in STRUCTURE]
        members = self.nodes[node_id]["properties"].get("members")
        names += members.split("; ") if members else []
        return {"children": names[:shown], "child_count": len(names)} if names else {}

    @property
    def ontology(self):
        """Domains, sub-domains and subjects for the graph's nodes, built on first use."""
        if self._ontology is None:
            self._ontology = Ontology(self.nodes, rules=self.rules, edges=self.edges)
        return self._ontology

    def placement(self, node_id):
        """The domain and sub-domain a node belongs to, then its subjects, outermost first."""
        place = self.ontology.place(node_id)  # one of a record's values is where the record is
        return [self._item(item) for item in place] if place else []

    def _item(self, item_id, keys=("id", "level", "name", "path")):
        """An ontology item's facts for the explorer. A sub-domain or subject says whether it was
        split into subjects, so the explorer opens its entities directly when it was not."""
        item = self.ontology.items[item_id]
        return {**{key: item[key] for key in keys},
                **({"has_subjects": bool(item["children"])} if item["level"] in ("subdomain", "subject") else {})}

    def ontology_view(self, level="domain", scope=None, limit=300, categories=CATEGORIES):
        """One level of the ontology under scope (an item ID; None for everything): its items, or
        for the entity level its most-referenced nodes, each grouped under its parent (an entity
        under its innermost subject, or its sub-domain) inside the parent's parent (`outer`), and
        the reference edges among them, counted between groups."""
        ontology = self.ontology
        if level not in LEVELS:
            raise ValueError(f"unknown level {level!r}")
        depth = LEVELS.index(level)
        if scope is not None and scope not in ontology.items:
            raise KeyError(scope)
        lineage = ontology.lineage(scope) if scope else []
        if level == "subject" and lineage and lineage[-1]["level"] == "subject":
            # Subjects nest. A subject with sub-subjects shows them; one without, shown from its
            # entities, shows its siblings.
            if not lineage[-1]["children"]:
                lineage = lineage[:-1]
            depth = len(lineage)
        # A scope at or below the level shown is widened to its ancestor one level up.
        if level != "entity":  # entities of any item, however deep, are shown whole
            lineage = lineage[:depth]
        scope = lineage[-1]["id"] if lineage else None
        members = [node_id for node_id in ontology.members(scope) if self.categories[node_id] in categories]
        if level == "subject" and not any(len(ontology.placement[node_id]) > depth for node_id in members):
            # Nothing here was split into subjects (zooming out from the entities of a small sub-domain).
            return self.ontology_view("subdomain", scope, limit, categories)
        crumbs = [self._item(item["id"], ("id", "level", "name")) for item in lineage]
        if level == "entity":
            chosen = sorted(members, key=lambda node_id: (-self.weights[node_id], node_id))[:limit]
            selected = set(chosen)
            nodes = []
            for node_id in chosen:
                _, sub_id, *subjects = ontology.placement[node_id]
                home = subjects[-1] if subjects else sub_id
                nodes.append({**self.summary(node_id), **self._groups(home, ontology.items[home]["parent"])})
            links = [
                {"source": edge["source_id"], "target": edge["target_id"], "label": edge["label"],
                 "match": edge["properties"].get("match")}
                for node_id in chosen for edge in self.outgoing[node_id]
                if edge["target_id"] in selected and edge["label"] not in STRUCTURE
            ]
            return {"level": level, "scope": scope, "crumbs": crumbs, "nodes": nodes, "links": links,
                    "total": len(members)}
        item_of = {node_id: ontology.placement[node_id][depth] for node_id in members
                   if len(ontology.placement[node_id]) > depth}
        counts, cats, types = Counter(item_of.values()), defaultdict(Counter), defaultdict(Counter)
        below, leaves = defaultdict(Counter), defaultdict(list)  # what lies one level down, per item
        for node_id, item in item_of.items():
            cats[item][self.categories[node_id]] += 1
            types[item][self.types[node_id]] += 1
            place = ontology.placement[node_id]
            if len(place) > depth + 1:
                below[item][place[depth + 1]] += 1
            else:
                leaves[item].append(node_id)
        nodes = []
        for item_id, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
            item = ontology.items[item_id]
            # Grouped by the parent's ID: two domains can each have a sub-domain called "tests".
            parent = item["parent"]
            nodes.append({"id": item_id, "label": level, "title": item["name"], "path": item["path"],
                          "count": count, "degree": count, "category": cats[item_id].most_common(1)[0][0],
                          **self._groups(parent, ontology.items[parent]["parent"] if parent else None),
                          "types": types[item_id].most_common(4), "aggregate": True,
                          **self._children(item_id, below[item_id], leaves[item_id]),
                          **({"has_subjects": bool(item["children"])} if level in ("subdomain", "subject") else {})})
        weights = Counter()
        for edge in self.edges:
            source, target = item_of.get(edge["source_id"]), item_of.get(edge["target_id"])
            if edge["label"] not in STRUCTURE and source and target and source != target:
                weights[source, target] += 1
        links = [{"source": source, "target": target, "label": "references", "weight": weight}
                 for (source, target), weight in sorted(weights.items())]
        return {"level": level, "scope": scope, "crumbs": crumbs, "nodes": nodes, "links": links,
                "total": len(members)}

    def _children(self, item_id, below, leaves, shown=6):
        """The next level down inside an item, for the explorer to show beside it: its biggest
        child items, or if it has none its most-referenced entities, and how many more there are."""
        ontology = self.ontology
        if below:
            ranked = sorted(below.items(), key=lambda pair: (-pair[1], pair[0]))
            children = [{**self._item(child, ("id", "level", "name")), "count": count} for child, count in ranked[:shown]]
            return {"children": children, "more": max(0, len(ranked) - shown)}
        top = sorted(leaves, key=lambda node_id: (-self.weights[node_id], node_id))[:shown]
        children = [{"id": node_id, "level": "entity", "name": self.summary(node_id)["title"],
                     "count": self.weights[node_id]} for node_id in top]
        return {"children": children, "more": max(0, len(leaves) - shown)}

    def _groups(self, group, outer):
        """The ontology items a node of the view is drawn inside: its group (parent) and the
        group's own parent (outer), each with its title, or None."""
        items = self.ontology.items
        return {"group": group, "group_title": items[group]["name"] if group else None,
                "outer": outer, "outer_title": items[outer]["name"] if outer else None}

    def search(self, query, label=None, limit=50, categories=None):
        query = query.strip().lower()
        results = []
        for node_id, node in self.nodes.items():
            if label and node["label"] != label:
                continue
            if categories and self.categories[node_id] not in categories:
                continue
            props = node["properties"]
            name = (props.get("name") or props.get("title") or "").lower()
            if query and query not in name and query not in props["path"].lower():
                continue
            rank = (0 if name == query else 1 if name.startswith(query) else 2 if query in name else 3)
            results.append((rank, LABEL_ORDER.get(node["label"], 9), -self._degree(node_id), node_id))
        results.sort()
        return {"total": len(results), "results": [self.summary(r[-1]) for r in results[:limit]]}

    def _degree(self, node_id):
        """Mentions and links, the edges worth exploring; contains edges are not counted."""
        return self.weights[node_id]

    def overview(self, categories=CATEGORIES, limit=300, contains=False):
        """The most-referenced nodes in the given categories, and the edges among them."""
        chosen = sorted(
            (node_id for node_id in self.nodes
             if self.categories[node_id] in categories and (self.weights[node_id] or contains)
             and node_id not in self.ontology.attached),
            key=lambda node_id: (-self.weights[node_id], node_id))[:limit]
        selected = set(chosen)
        links = [
            {"source": edge["source_id"], "target": edge["target_id"], "label": edge["label"],
             "match": edge["properties"].get("match")}
            for node_id in chosen for edge in self.outgoing[node_id]
            if edge["target_id"] in selected and (contains or edge["label"] not in STRUCTURE)
        ]
        return {"nodes": [self.summary(node_id) for node_id in chosen], "links": links,
                "total": sum(self.categories[n] in categories and n not in self.ontology.attached
                             for n in self.nodes)}

    def node(self, node_id):
        node = self.nodes.get(node_id)
        if node is None:
            return None

        def describe(edge, other):
            evidence = dict(edge["properties"])
            if edge["label"] in {"mentions", "links_to", "has_value"} and self.repository:
                evidence["verified"] = self._text_at(evidence["path"], evidence["line"], evidence["text"])
            return {"label": edge["label"], "evidence": evidence, "node": {**self.summary(other), **self._held(other)}}

        return {
            **self.summary(node_id),
            "ontology": self.placement(node_id),
            "properties": node["properties"],
            "outgoing": [describe(edge, edge["target_id"]) for edge in self.outgoing[node_id]],
            "incoming": [describe(edge, edge["source_id"]) for edge in self.incoming[node_id]],
        }

    def lines(self, path):
        """Lines of a file in the graph, read from the repository; None if unavailable."""
        if not self.repository or path not in self.paths:
            return None
        if path not in self._lines:
            file = (self.repository / path).resolve()
            try:
                inside = file.is_relative_to(self.repository) and file.is_file()
                self._lines[path] = file.read_text(encoding="utf-8").splitlines() if inside else None
            except (OSError, UnicodeDecodeError):
                self._lines[path] = None
        return self._lines[path]

    def raw(self, path):
        """Bytes and media type of an image asset in the graph; None otherwise."""
        media = IMAGES.get(Path(path).suffix.lower())
        node = self.nodes.get(f"file:{quote(path, safe='/')}")
        if not self.repository or media is None or node is None or node["label"] != "asset":
            return None
        file = (self.repository / path).resolve()
        try:
            if file.is_relative_to(self.repository) and file.is_file():
                return file.read_bytes(), media
        except OSError:
            pass
        return None

    def source(self, path, start, end, context=3):
        lines = self.lines(path)
        if lines is None:
            return None
        first = max(1, start - context)
        last = min(len(lines), max(end, start) + context, first + 400)
        return {"path": path, "first": first, "start": start, "end": end,
                "lines": lines[first - 1:last]}

    def _text_at(self, path, line, text):
        lines = self.lines(path)
        if lines is None or not 1 <= line <= len(lines):
            return False
        return text in "\n".join(lines[line - 1:line + text.count("\n")])


def make_handler(index):
    page = files("k_graph").joinpath("explorer.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body, content_type="application/json; charset=utf-8", policy=None):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", policy or (
                "default-src 'none'; script-src 'self' 'unsafe-inline'; "
                "style-src 'unsafe-inline'; connect-src 'self'; img-src 'self'"))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            try:
                if url.path == "/":
                    return self.send(200, page, "text/html; charset=utf-8")
                if url.path == "/api/stats":
                    return self.send(200, index.stats())
                if url.path.startswith("/static/") and url.path[8:] in STATIC:
                    body = files("k_graph").joinpath("static", url.path[8:]).read_bytes()
                    return self.send(200, body, STATIC[url.path[8:]])
                categories = set(filter(None, query.get("categories", "").split(","))) or set(CATEGORIES)
                if url.path == "/api/search":
                    limit = min(int(query.get("limit", 50)), 500)
                    return self.send(200, index.search(query.get("q", ""), query.get("label"), limit,
                                                       categories))
                if url.path == "/api/overview":
                    limit = min(int(query.get("limit", 300)), 5000)
                    return self.send(200, index.overview(categories, limit, query.get("contains") == "1"))
                if url.path == "/api/ontology":
                    limit = min(int(query.get("limit", 300)), 5000)
                    try:
                        return self.send(200, index.ontology_view(query.get("level", "domain"),
                                                                  query.get("scope") or None, limit, categories))
                    except KeyError:
                        return self.send(404, {"error": "no such ontology item"})
                if url.path == "/api/node":
                    result = index.node(query.get("id", ""))
                    return self.send(200, result) if result else self.send(404, {"error": "no such node"})
                if url.path == "/api/raw":
                    result = index.raw(query.get("path", ""))
                    if result is None:
                        return self.send(404, {"error": "not an image asset in the graph"})
                    # Sandboxed, so an SVG opened directly cannot run script in this origin.
                    return self.send(200, result[0], result[1], policy="sandbox; default-src 'none'; style-src 'unsafe-inline'")
                if url.path == "/api/source":
                    start = int(query.get("start", 1))
                    result = index.source(query.get("path", ""), start, int(query.get("end", start)))
                    return self.send(200, result) if result else self.send(404, {"error": "source unavailable"})
            except ValueError:
                return self.send(400, {"error": "bad request"})
            return self.send(404, {"error": "not found"})

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description="Explore a k-graph knowledge graph in a browser.")
    parser.add_argument("graph", type=Path, help="Graph JSON written by k-graph")
    parser.add_argument("--repository", type=Path,
                        help="Repository the graph was built from, to show source lines and check evidence")
    parser.add_argument("--ontology", type=Path, metavar="PATH",
                        help=f"Rules file naming the ontology's domains by concept (default: {RULES_PATH} "
                             "in --repository, if present)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if args.repository is not None and not args.repository.is_dir():
        hint = ""
        if '"' in str(args.repository):
            # Windows PowerShell 5.1 quotes an argument with spaces, so a trailing backslash
            # escapes the closing quote: '..\My Repo\' arrives as ..\My Repo" plus the
            # arguments after it.
            hint = "\nRemove the trailing backslash from the --repository path."
        parser.exit(1, f"k-graph-explore: --repository is not a directory: {args.repository}{hint}\n")
    try:
        index = GraphIndex(args.graph, args.repository, args.ontology)
    except (OSError, ValueError) as error:
        parser.exit(1, f"k-graph-explore: {error}\n")
    server = ThreadingHTTPServer((args.host, args.port), make_handler(index))
    url = f"http://{args.host}:{server.server_address[1]}/"
    if index.missing_files:
        print(f"k-graph-explore: warning: {len(index.missing_files)} of {len(index.paths)} files in "
              f"{args.graph} are not in {index.repository} (first: {index.missing_files[0]}). "
              "Was the graph built from another repository? "
              "Build it with: k-graph <repository> --output <graph>", file=sys.stderr)
    print(f"Exploring {len(index.nodes)} nodes and {len(index.edges)} edges at {url} (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
