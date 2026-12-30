"""Compare explicit intra-project function calls with the PyCG Python engine."""

import argparse
import json
import shutil
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from codegraph.indexer import index_project


def compare(root, scopes, focus, import_root=None):
    pycg_version = version("pycg")
    if pycg_version != "1.0.0":
        raise ValueError("This comparison expects the PyCG Python engine 1.0.0")

    def included(path):
        return not scopes or any(path == scope or path.startswith(scope + "/") for scope in scopes)

    started = perf_counter()
    index = index_project(root, use_pycg=False)
    baseline_time = perf_counter() - started
    paths = sorted(path for path in index.sources if included(path))
    if not paths:
        raise ValueError("No indexed Python files match the selected paths")
    prefix = ""
    if import_root is not None:
        package = (root / import_root).resolve(strict=True)
        if not package.is_dir():
            raise ValueError("The import root must be a project directory")
        relative = package.relative_to(root).as_posix()
        if relative != ".":
            prefix = relative + "/"
    paths_by_module = {path.removeprefix(prefix): path for path in paths}
    if len(paths_by_module) != len(paths):
        raise ValueError("The selected import root maps multiple files to the same module path")
    with TemporaryDirectory(prefix="codegraph-pycg-") as output:
        scratch = Path(output)
        document = scratch / "calls.json"
        working_dir = root
        if prefix:
            # PyCG takes one package root. Mirror the selected sources so both src imports
            # and repository-level scripts keep their logical module names.
            working_dir = scratch / "sources"
            for logical, original in paths_by_module.items():
                path = working_dir / logical
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / original, path)
        started = perf_counter()
        subprocess.run([sys.executable, "-B", "-m", "pycg", "--package", ".", "-o", str(document), *paths_by_module],
                       cwd=working_dir, check=True, timeout=180)
        pycg_time = perf_counter() - started
        pycg = json.loads(document.read_text(encoding="utf-8"))

    selected = set(paths)
    functions = {(node["path"], node["line"]): node["id"] for node in index.graph["nodes"]
                 if node["kind"] == "function" and node["path"] in selected}
    ids = set(functions.values())
    pairs = {}
    for name, definition in pycg["definitions"].items():
        if definition["kind"] == "function":
            logical = pycg["modules"][definition["module"]]["file"]
            node_id = functions.get((paths_by_module.get(logical), definition["lines"][0]))
            if node_id:
                pairs[name] = node_id
    baseline = {(site["source"], site["target"], site["line"]) for site in index.graph["calls"]
                if site["source"] in ids and site["target"] in ids}
    other = {(pairs[caller], pairs[target], site["line"])
             for caller, sites in pycg["calls"].items() if caller in pairs
             for site in sites if "implicit" not in site and "module" not in site
             for target in site["callees"] if target in pairs}
    print(f"PyCG {pycg_version} · {len(paths)} files · {len(pairs)}/{len(functions)} matched function definitions")
    print(f"Code Graph indexing {baseline_time:.2f}s · PyCG process {pycg_time:.2f}s")
    print(f"Shared sites: {len(baseline & other)} · Code Graph only: {len(baseline - other)} · PyCG only: {len(other - baseline)}")
    if focus:
        for label, sites in (("Both", baseline & other), ("Code Graph only", baseline - other), ("PyCG only", other - baseline)):
            for caller, target, line in sorted(sites):
                source, dest = index.nodes[caller], index.nodes[target]
                if any(term in node["qualified"] for node in (source, dest) for term in focus):
                    print(f"{label}: {source['qualified']} -> {dest['qualified']} ({source['path']}:{line})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("paths", nargs="*", help="Project-relative files or directories")
    parser.add_argument("--focus", action="append", default=[], help="Show sites matching a qualified-name substring")
    parser.add_argument("--import-root", type=Path, help="Project-relative import root, e.g. src in a src layout")
    args = parser.parse_args()
    compare(args.root.resolve(strict=True), [path.replace("\\", "/").rstrip("/") for path in args.paths],
            args.focus, args.import_root)
