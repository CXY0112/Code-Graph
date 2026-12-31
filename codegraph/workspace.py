"""Combine language indexes into the shared workbench snapshot."""

from . import cpp, database, frontend, http_routes, rust
from .analysis import ProjectIndex
from .indexer import aggregate_groups, discover, index_project


def index_workspace(root, *, frontend_scope=None, selected=None, rust_layout=None, rust_offsets=None):
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("请选择项目目录")
    if selected is None:
        paths, warnings = discover(root, cpp.EXTENSIONS, limit=cpp.MAX_FILES, language="C++")
        rust_paths, rust_warnings = discover(root, rust.EXTENSIONS, limit=rust.MAX_FILES, language="Rust")
    else:
        paths, warnings = selected["cpp"], []
        rust_paths, rust_warnings = selected.get("rust", ()), []
    native = cpp.scan(root, paths, warnings) if paths else cpp.CppIndex()
    rust_index = rust.scan(root, rust_paths, rust_warnings, layout=rust_layout, offsets=rust_offsets) if rust_paths else rust.RustIndex()
    web = frontend.scan(root, frontend_scope, paths=None if selected is None else selected["web"],
                        native_bindings=bool(rust_index.bindings.get("node-api")))
    pyo3 = rust_index.bindings.get("pyo3", {})
    python_bindings = {key: value for key, value in (native.bindings | pyo3).items()
                       if key not in native.bindings or key not in pyo3}
    python = index_project(root, bindings=python_bindings, paths=None if selected is None else selected["python"])
    queries = database.scan(root, python, paths=None if selected is None else selected["database"])
    if not paths and not rust_paths and not web.nodes and not queries.nodes and not queries.analyzers and not queries.warnings:
        return python
    base = python.graph
    nodes = {node["id"]: node for node in base["nodes"]} | native.nodes | web.nodes | queries.nodes | rust_index.nodes
    calls = [*base["calls"], *base.get("bridgeCalls", ()), *native.calls, *web.calls, *queries.calls, *rust_index.calls]
    bindings = rust_index.bindings.get("node-api", {})
    for site in web.native_calls:
        key = f"{site['module']}.{site['export']}"
        if binding := bindings.get(key):
            calls.append({**site, "target": binding["target"], "analyzer": "node-api", "bridge": binding})
    imports = [*base["imports"], *native.includes, *web.imports, *rust_index.imports]
    groups = {}
    for node in nodes.values():
        if node["kind"] == "file":
            group = groups.setdefault(node["group"], {"id": node["group"], "kind": "group",
                                                      "name": node["group"].removeprefix("g:"), "files": []})
            group["files"].append(node["id"])
    capabilities = ["source"]
    if native.active:
        capabilities += ["calls", "imports", "references"]
    clangd = {"id": "clangd", "language": "cpp", "available": native.active, "capabilities": capabilities}
    if native.version:
        clangd["version"] = native.version
    analyzers = [python.analyzer] if python.sources else []
    if native.nodes:
        analyzers.append(clangd)
    if rust_paths:
        analyzers.append(rust_index.analyzer())
    analyzers.extend(web.analyzers)
    analyzers.extend(queries.analyzers)
    graph = {"name": base["name"], "path": base["path"], "nodes": list(nodes.values()), "calls": calls,
             "imports": imports, "references": [*native.references, *web.references, *rust_index.references], "groups": list(groups.values()),
             "requests": http_routes.connect(python, web),
             "framework": web.framework,
             "dataRelations": [*base["dataRelations"], *queries.data],
             "columnRelations": queries.columns,
             "groupEdges": aggregate_groups(nodes, calls, imports), "entries": [*base["entries"], *web.entries],
             "unknown": base["unknown"],
             "warnings": list(dict.fromkeys([*base["warnings"], *warnings, *web.warnings, *queries.warnings, *rust_warnings]))}
    if rust_paths:
        graph["rustAnalysis"] = {"files": rust_index.coverage, "profile": rust_index.profile}
        for path, info in rust_index.coverage.items():
            if file := nodes.get(f"f:{path}"):
                file.update(analysisState=info["state"], analysisProgress=info)
    primary = next(iter(analyzers), python.analyzer)
    return ProjectIndex(graph, python.sources | native.sources | web.sources | queries.sources | rust_index.sources,
                        language=primary["language"], analyzer=primary["id"],
                        analyzer_version=primary.get("version"), analyzers=analyzers,
                        method_candidates=python.method_candidates if python.sources else None,
                        candidate_calls=python.candidate_calls, python_sources=python.python_sources)
