"""Budgeted, revision-scoped JARVIS precision analysis for Python entry points."""

import json
import os
import subprocess
import sys
from collections import defaultdict, deque
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic

from .pycg_backend import site_key


MAX_ENTRIES = 10
SECONDS_PER_ENTRY = 2.5
VERSION = "0.1.0rc7"
RUNNER = Path(__file__).with_name("jarvis_runner.py")


def engine_path():
    if override := os.environ.get("CODEGRAPH_JARVIS_SOURCE"):
        path = Path(override).expanduser().resolve()
        return path if (path / "jarviscg" / "core.py").is_file() else None
    try:
        engine = distribution("jarviscg")
    except PackageNotFoundError:
        return None
    return Path(engine.locate_file("")).resolve() if engine.version == VERSION else None


def entry_points(index, node):
    def python_function(item):
        return (item["kind"] == "function" and item["language"] == "python"
                and item["path"] in index.python_sources and index.python_sources[item["path"]].module)

    if node["kind"] == "function":
        return [node] if python_function(node) else []
    if node["kind"] == "file":
        functions = [item for item in index.functions_by_file.get(node["id"], ()) if python_function(item)]
        unknown = index.graph["unknown"]
        functions.sort(key=lambda item: (-bool(unknown.get(item["id"]) or item["id"] in index.candidate_owners),
                                         item["line"], item["id"]))
        return functions[:MAX_ENTRIES]
    if node["kind"] == "data":
        def actors(site):
            evidence = index.nodes[site["evidenceNode"]]
            if evidence["kind"] == "query":
                return [edge["source"] for kind, edge in index.incoming[evidence["id"]]
                        if kind == "call" and python_function(index.nodes[edge["source"]])]
            return [evidence["id"]] if python_function(evidence) else []

        sides = {kind: deque(dict.fromkeys(actor for edge_kind, site in relations if edge_kind in {kind, f"column-{kind}"}
                                           for actor in actors(site)))
                 for kind, relations in (("write", index.outgoing[node["id"]]), ("read", index.incoming[node["id"]]))}
        chosen = {}
        while len(chosen) < MAX_ENTRIES and any(sides.values()):
            for queue in sides.values():
                if queue and len(chosen) < MAX_ENTRIES:
                    key = queue.popleft()
                    chosen[key] = index.nodes[key]
        return list(chosen.values())
    return []


def evidence_for(index, project, document, entry):
    if entry["qualified"] not in document["definitions"]:
        return {"status": "failed", "calls": [], "unmapped": 0}
    names = defaultdict(list)
    for node in index.nodes.values():
        source = index.python_sources.get(node.get("path"))
        if node["kind"] in {"class", "function", "file"} and source and source.project == project:
            names[node["qualified"]].append(node)
    pairs = []
    start = entry["qualified"]
    queue = deque([start])
    visited = {start}
    while queue:
        caller = queue.popleft()
        for callee in document["calls"].get(caller, ()):
            pairs.append((caller, callee))
            if callee not in visited:
                queue.append(callee)
                visited.add(callee)
    existing = defaultdict(list)
    relevant = {(names[caller][0]["id"], names[callee][0]["id"]) for caller, callee in pairs
                if len(names[caller]) == len(names[callee]) == 1}
    for site in index.candidates(refined=False) if relevant else ():
        if (site["source"], site["target"]) not in relevant:
            continue
        existing[site["source"], site["target"]].append(site)
    resolved = {(site["source"], site["target"]) for site in index.graph["calls"]}
    witnessed = {}
    unmapped = 0
    for caller, callee in pairs:
        if len(names[caller]) != 1 or len(names[callee]) != 1:
            continue
        source, target = names[caller][0], names[callee][0]
        pair = source["id"], target["id"]
        choices = existing[pair]
        if len(choices) == 1 and "column" in choices[0]:
            site = choices[0]
            basis = "candidate-site"
        elif choices:
            unmapped += 1
            continue
        elif pair in resolved:
            continue
        else:
            choices = [site for site in index.graph["unknown"].get(source["id"], ())
                       if site["label"].rsplit(".", 1)[-1] == target["name"] and "column" in site]
            if len(choices) != 1:
                unmapped += 1
                continue
            site = {**choices[0], "source": pair[0], "target": pair[1], "dynamic": True, "analyzer": "jarvis"}
            basis = "unique-syntax"
        witnessed[(*site_key(site), site["target"])] = {
            **site, "refinement": {"analyzer": "jarvis", "version": VERSION, "entry": entry["id"],
                                   "basis": basis, "granularity": "caller-target"},
        }
    return {"status": "complete", "calls": list(witnessed.values()), "unmapped": unmapped}


class Precision:
    def __init__(self):
        self.lock = Lock()
        self.running = {}

    def request(self, index, node, *, start):
        engine = engine_path()
        entries = entry_points(index, node)
        if not entries or engine is None:
            return {"status": "no-entries" if not entries else "unavailable", "entries": [],
                    "uncached": 0, "budget": 0}
        key = index.identity["id"]
        ids = [entry["id"] for entry in entries]
        config = str(engine), VERSION
        with self.lock:
            cache = index.precision_cache.setdefault(config, {})
            pending = [entry for entry in entries if entry["id"] not in cache]
            active = self.running.get(key)
            if active and active["revision"] == index.identity["revision"] and active["node"] == node["id"]:
                return active["report"]
            history_key = (config, node["id"])
            report = index.precision_reports.get(history_key)
            if not start and report is not None:
                return report
            if not pending:
                return self.report(entries, [], cache, "complete")
            if not start or active:
                if start:
                    return self.report(entries, pending, cache, "busy")
                return self.report(entries, pending, cache, "idle")
            report = self.report(entries, pending, cache, "running")
            index.precision_reports.pop(history_key, None)
            self.running[key] = {"revision": index.identity["revision"], "node": node["id"], "report": report}
            Thread(target=self.run, args=(index, key, config, node["id"], ids, pending, engine),
                   daemon=False).start()
            return report

    @staticmethod
    def report(entries, pending, cache, status):
        return {"status": status, "entries": [{"id": entry["id"], "qualified": entry["qualified"],
                                              "result": cache.get(entry["id"], {}).get("status", "pending")}
                                             for entry in entries],
                "uncached": len(pending), "budget": SECONDS_PER_ENTRY * len(pending),
                "unmapped": sum(cache.get(entry["id"], {}).get("unmapped", 0) for entry in entries)}

    def run(self, index, key, config, node, ids, pending, engine):
        completed = {}
        try:
            with TemporaryDirectory(prefix="codegraph-jarvis-") as folder:
                scratch = Path(folder)
                deadline = monotonic() + SECONDS_PER_ENTRY * len(pending)
                projects = {}
                by_file = defaultdict(list)
                for entry in pending:
                    by_file[entry["path"]].append(entry)
                for path, entries in by_file.items():
                    source = index.python_sources[path]
                    try:
                        if source.project not in projects:
                            projects[source.project] = self.snapshot(index, scratch, source.project, len(projects), deadline)
                        document = self.analyze(engine, scratch, projects[source.project], source, entries, deadline)
                        completed.update((entry["id"], evidence_for(index, source.project, document, entry))
                                         for entry in entries)
                    except subprocess.TimeoutExpired:
                        for entry in entries:
                            completed[entry["id"]] = {"status": "timeout", "calls": [], "unmapped": 0}
                    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                        for entry in entries:
                            completed.setdefault(entry["id"], {"status": "failed", "calls": [], "unmapped": 0})
        except OSError:
            for entry in pending:
                completed.setdefault(entry["id"], {"status": "failed", "calls": [], "unmapped": 0})
        finally:
            with self.lock:
                entries = [index.nodes[entry_id] for entry_id in ids]
                successful = {entry: result for entry, result in completed.items() if result["status"] == "complete"}
                cache = index.precision_cache[config]
                cache.update(successful)
                index.store_refinements(site for result in successful.values() for site in result["calls"])
                status = "complete" if all(key in cache for key in ids) else "partial"
                index.precision_reports[config, node] = self.report(entries, pending, cache | completed, status)
                self.running.pop(key)

    @staticmethod
    def snapshot(index, scratch, project, number, deadline):
        snapshot = scratch / f"sources-{number}.json"
        modules = {}
        for source in index.python_sources.values():
            if source.project != project or source.content is None or not source.module:
                continue
            if monotonic() >= deadline:
                raise subprocess.TimeoutExpired("JARVIS", 0)
            if source.module in modules:
                raise ValueError("Duplicate Python module")
            modules[source.module] = {"path": source.logical_path, "text": "\n".join(source.lines)}
        snapshot.write_text(json.dumps(modules, ensure_ascii=False), encoding="utf-8")
        return snapshot

    @staticmethod
    def analyze(engine, scratch, snapshot, source, entries, deadline):
        manifest = scratch / "input.json"
        destination = scratch / "output.json"
        manifest.write_text(json.dumps({"snapshot": str(snapshot), "file": source.logical_path,
                                        "entries": [entry["qualified"] for entry in entries]}), encoding="utf-8")
        remaining = min(SECONDS_PER_ENTRY * len(entries), deadline - monotonic())
        if remaining <= 0:
            raise subprocess.TimeoutExpired("JARVIS", 0)
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(RUNNER), str(engine),
                        str(manifest), str(destination)], check=True, timeout=remaining,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return json.loads(destination.read_text(encoding="utf-8"))
