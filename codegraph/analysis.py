"""Shared snapshot contract for language analyzers and graph consumers."""

from collections import defaultdict
from collections.abc import Callable
from os.path import normcase
from pathlib import Path, PurePosixPath
from stat import S_ISREG
from threading import Lock
from typing import Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

from .pycg_backend import site_key


ROOT = "d:"


class Analyzer(Protocol):
    def __call__(self, root: Path) -> "ProjectIndex": ...


class ProjectIndex:
    def __init__(self, graph: dict, sources: dict[str, list[str]], *, language: str,
                 analyzer: str, analyzer_version: str | None = None,
                 method_candidates: Callable[[str, str], list[dict]] | None = None,
                 analyzers: list[dict] | None = None, candidate_calls=None, python_sources=None, source_loader=None):
        self.graph = graph
        self.sources = sources
        self.source_loader = source_loader
        self.method_candidates = method_candidates
        self.candidate_calls = candidate_calls
        self.python_sources = python_sources or {}
        self._candidate_lock = Lock()
        self._candidates = None
        self.candidate_owners = frozenset()
        self._refinements = {}
        self.precision_cache = {}
        self.precision_reports = {}
        self.identity = {
            "id": uuid5(NAMESPACE_URL, normcase(graph["path"])).hex,
            "revision": uuid4().hex,
            "name": graph["name"],
            "path": graph["path"],
        }
        capabilities = ["calls", "imports", "source"]
        if "references" in graph:
            capabilities.append("references")
        if "dataRelations" in graph:
            capabilities.extend(["read", "write"])
        if method_candidates is not None:
            capabilities.append("dispatch")
        self.analyzer = {"id": analyzer, "language": language, "capabilities": capabilities}
        if analyzer_version is not None:
            self.analyzer["version"] = analyzer_version
        if analyzers:
            self.analyzer = analyzers[0]
        graph.update(project=self.identity, analyzer=self.analyzer, analyzers=analyzers or [self.analyzer])
        folders = {ROOT: {"id": ROOT, "kind": "folder", "name": "项目根目录",
                          "qualified": ".", "fileCount": 0, "parent": None}}
        for node in graph["nodes"]:
            node.setdefault("language", language)
            node["file"] = f"f:{node['path']}"
            if node["kind"] != "file":
                continue
            folders[ROOT]["fileCount"] += 1
            segments = PurePosixPath(node["path"]).parts[:-1]
            parent = ROOT
            for depth, name in enumerate(segments, 1):
                qualified = "/".join(segments[:depth])
                folder_id = f"d:{qualified}"
                folder = folders.setdefault(folder_id, {"id": folder_id, "kind": "folder", "name": name,
                                                       "qualified": qualified, "fileCount": 0, "parent": parent})
                folder["fileCount"] += 1
                parent = folder_id
            node["parent"] = parent
        graph["folders"] = list(folders.values())
        self.nodes = {node["id"]: node for node in graph["nodes"]} | folders
        self.references = defaultdict(list)
        self.children = defaultdict(list)
        self.functions_by_file = defaultdict(list)
        for node in self.nodes.values():
            self.references[node.get("path"), node["kind"], node["qualified"]].append(node)
            if node["parent"]:
                self.children[node["parent"]].append(node)
            if node["kind"] == "function":
                self.functions_by_file[node["file"]].append(node)
        self.incoming = defaultdict(list)
        self.outgoing = defaultdict(list)
        self.query_lineage = defaultdict(list)
        for kind, key in (("call", "calls"), ("import", "imports"), ("reference", "references"), ("request", "requests")):
            for site in graph.get(key, ()):
                self.outgoing[site["source"]].append((kind, site))
                self.incoming[site["target"]].append((kind, site))
        for site in (*graph.get("dataRelations", ()), *graph.get("columnRelations", ()), *graph.get("framework", ())):
            self.outgoing[site["source"]].append((site["kind"], site))
            self.incoming[site["target"]].append((site["kind"], site))
            if site["kind"] == "lineage":
                self.query_lineage[site["evidenceNode"]].append(site)

    def candidates(self, *, refined=True):
        with self._candidate_lock:
            if self._candidates is None:
                self._candidates = self.candidate_calls() if self.candidate_calls else []
                self.candidate_owners = frozenset(site["source"] for site in self._candidates)
            if not refined or not self._refinements:
                return self._candidates
            combined = {(*site_key(site), site["target"]): site for site in self._candidates}
            return list((combined | self._refinements).values())

    def store_refinements(self, sites):
        with self._candidate_lock:
            for site in sites:
                self._refinements[(*site_key(site), site["target"])] = site

    def dispatch(self, node_id: str):
        node = self.nodes.get(node_id)
        if (not node or node["kind"] != "function" or node["language"] != self.analyzer["language"]
                or self.method_candidates is None):
            return None
        sites = self.method_candidates(node_id, node["name"])
        with self._candidate_lock:
            if not self._refinements:
                return sites
            return list(({(*site_key(site), site["target"]): site for site in sites} |
                         {key: site for key, site in self._refinements.items()
                          if node_id in (site["source"], site["target"])}).values())

    def source_lines(self, path):
        if path in self.sources:
            return self.sources[path]
        return self.source_loader(path) if self.source_loader else None

    def modified_at(self, node):
        root = Path(self.identity["path"])
        if node["kind"] == "folder":
            prefix = "" if node["id"] == ROOT else node["qualified"] + "/"
            paths = (item["path"] for item in self.graph["nodes"]
                     if item["kind"] == "file" and item["path"].startswith(prefix))
        else:
            paths = (node["path"],) if node.get("path") else ()
        timestamps = []
        for path in paths:
            source = root / path
            try:
                resolved = source.resolve(strict=True)
                if resolved == source and resolved.is_relative_to(root):
                    info = resolved.stat()
                    if S_ISREG(info.st_mode):
                        timestamps.append(info.st_mtime_ns // 1_000_000)
            except (OSError, RuntimeError):
                continue
        return max(timestamps, default=None)

    def preview(self, node_id: str, start: int | None = None, *, lines=None):
        node = self.nodes.get(node_id)
        if not node or "path" not in node:
            return None
        if lines is None:
            lines = self.source_lines(node["path"])
        if lines is None:
            return None
        start = max(1, min(start or node["line"], max(1, len(lines))))
        end = min(start + 79, len(lines))
        if start == node["line"] and node.get("analysisState") != "catalog":
            end = min(end, node["end"])
        return {"path": node["path"], "start": start, "end": end, "total": len(lines),
                "lines": lines[start - 1:end]}
