"""Run PyCG over the indexed sources and map its call sites back to the graph."""

import json
import os
import subprocess
import sys
from collections import defaultdict
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory


VERSION = "1.0.0"
TIMEOUT = 45
RUNNER = """
import json, runpy, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
args = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))
sys.argv[:] = ['pycg', *args]
runpy.run_module('pycg', run_name='__main__', alter_sys=True)
"""


def run(sources, *, timeout=TIMEOUT):
    engine = distribution("pycg")
    if engine.version != VERSION:
        raise ValueError(f"需要 PyCG {VERSION}，当前版本为 {engine.version}")
    originals = {}
    occupied = set()
    with TemporaryDirectory(prefix="codegraph-pycg-") as folder:
        scratch = Path(folder)
        mirror = scratch / "sources"
        mirror.mkdir()
        for source in sources.values():
            if source.content is None:
                continue
            logical = source.logical_path
            key = os.path.normcase(logical)
            if key in occupied:
                raise ValueError("多个源文件映射到同一个 PyCG 导入路径")
            occupied.add(key)
            originals[logical] = source.path
            location = mirror / logical
            location.parent.mkdir(parents=True, exist_ok=True)
            location.write_bytes(source.content)
        if not originals:
            return {}, originals
        document = scratch / "calls.json"
        manifest = scratch / "arguments.json"
        manifest.write_text(json.dumps(["--package", ".", "-o", str(document),
                                        *(f"./{path}" for path in originals)]), encoding="utf-8")
        # Keep the analyzed project off Python's import path and the worker off MCP's stdin.
        subprocess.run([sys.executable, "-I", "-B", "-c", RUNNER,
                        str(engine.locate_file("").resolve()), str(manifest)], cwd=mirror,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                       timeout=timeout, check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return json.loads(document.read_text(encoding="utf-8")), originals


def site_key(site):
    return (site["source"], site["line"], site["column"], site["endLine"], site["endColumn"])


class Calls:
    def __init__(self, document, originals, nodes, static_calls):
        self.resolved = []
        self.candidates = defaultdict(list)
        self.sites = []
        definitions = {(node["path"], node["line"], node["kind"]): node for node in nodes.values()}
        mapped = {}
        for name, definition in document.get("definitions", {}).items():
            logical = document["modules"][definition["module"]]["file"]
            kind = definition["kind"]
            key = (originals.get(logical), 1, "file") if kind == "module" else (
                originals.get(logical), definition["lines"][0], kind)
            if key in definitions:
                mapped[name] = definitions[key]

        witnesses = {site_key(site): site for site in static_calls}
        covered = set()
        seen = set()
        for name, sites in document.get("calls", {}).items():
            caller = mapped.get(name)
            if caller is None:
                continue
            for reported in sites:
                if "module" in reported:
                    continue  # A site from a different file cannot be opened on this caller.
                site = {"source": caller["id"], "line": reported["line"], "column": reported["col"],
                        "endLine": reported["end"][0], "endColumn": reported["end"][1], "analyzer": "pycg"}
                key = site_key(site)
                witness = witnesses.get(key)
                targets = reported["callees"]
                implicit = reported.get("implicit")
                for target_name in targets:
                    definition = mapped.get(target_name)
                    if definition is None:
                        continue
                    target = definition["id"]
                    if witness and definition["name"] == "__init__" and definition["parent"] == witness["target"]:
                        target = witness["target"]
                    if implicit and witness and witness["target"] == target:
                        continue
                    if not implicit:
                        covered.add(key)
                    confirmed = not implicit and len(targets) == 1 and witness is not None and witness["target"] == target
                    unique = (*key, target, bool(confirmed))
                    if unique in seen:
                        continue
                    seen.add(unique)
                    edge = {**site, "target": target, "label": witness["label"] if witness else definition["name"]}
                    if confirmed:
                        self.resolved.append(edge)
                    else:
                        edge["dynamic"] = True
                        self.sites.append(edge)
                        self.candidates[caller["id"]].append(edge)
                        if target != caller["id"]:
                            self.candidates[target].append(edge)

        # Retain straightforward AST evidence where PyCG had no project target for the site.
        self.resolved.extend(site for site in static_calls if site_key(site) not in covered)

    def related(self, node_id, _name):
        return self.candidates.get(node_id, [])
