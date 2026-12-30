"""Combine language indexes into the shared workbench snapshot."""

from . import cpp, frontend, http_routes
from .analysis import ProjectIndex
from .indexer import aggregate_groups, discover, index_project


def index_workspace(root, *, frontend_scope=None):
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("请选择项目目录")
    paths, warnings = discover(root, cpp.EXTENSIONS, limit=cpp.MAX_FILES, language="C++")
    web = frontend.scan(root, frontend_scope)
    if not paths and not web.nodes:
        return index_project(root)

    native = cpp.scan(root, paths, warnings) if paths else cpp.CppIndex()
    python = index_project(root, bindings=native.bindings)
    base = python.graph
    nodes = {node["id"]: node for node in base["nodes"]} | native.nodes | web.nodes
    calls = [*base["calls"], *base.get("bridgeCalls", ()), *native.calls, *web.calls]
    imports = [*base["imports"], *native.includes, *web.imports]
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
    analyzers.extend(web.analyzers)
    graph = {"name": base["name"], "path": base["path"], "nodes": list(nodes.values()), "calls": calls,
             "imports": imports, "references": [*native.references, *web.references], "groups": list(groups.values()),
             "requests": http_routes.connect(python, web),
             "framework": web.framework,
             "dataRelations": base["dataRelations"],
             "groupEdges": aggregate_groups(nodes, calls, imports), "entries": [*base["entries"], *web.entries],
             "unknown": base["unknown"], "warnings": list(dict.fromkeys([*base["warnings"], *warnings, *web.warnings]))}
    primary = analyzers[0]
    return ProjectIndex(graph, python.sources | native.sources | web.sources, language=primary["language"], analyzer=primary["id"],
                        analyzer_version=primary.get("version"), analyzers=analyzers,
                        method_candidates=python.method_candidates if python.sources else None,
                        candidate_calls=python.candidate_calls, python_sources=python.python_sources)
