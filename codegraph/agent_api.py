"""Versioned read-only access to the workbench's current graph snapshot."""

from collections import deque
from urllib.parse import urlencode

from .analysis import ROOT, ProjectIndex


PREFIX = "/api/v1/"


class QueryError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class AgentQuery:
    def __init__(self, index: ProjectIndex, origin: str, params: dict):
        self.index = index
        self.origin = origin
        self.params = params

    def value(self, name, default=""):
        return self.params.get(name, [default])[0]

    def number(self, name, default, maximum):
        try:
            value = int(self.value(name, default))
            if 1 <= value <= maximum:
                return value
        except ValueError:
            pass
        raise QueryError(400, f"{name} 应为 1 到 {maximum} 之间的整数")

    def node(self):
        node = self.index.nodes.get(self.value("id"))
        if node is None:
            raise QueryError(404, "找不到指定节点")
        return node

    def reference(self, node, line=None, *, revision=None):
        params = {"project": self.index.identity["id"], "revision": revision or self.index.identity["revision"],
                  "id": node["id"], "kind": node["kind"], "qualified": node["qualified"]}
        if "path" in node:
            params.update(path=node["path"], line=line or node["line"])
        return {**params, "api": self.origin + PREFIX, "open": f"{self.origin}/#node?{urlencode(params)}"}

    def project(self):
        graph = self.index.graph
        return {"analyzer": self.index.analyzer, "analyzers": graph["analyzers"],
                **({"rustProfile": graph["rustAnalysis"]["profile"]} if "rustAnalysis" in graph else {}),
                "root": self.reference(self.index.nodes[ROOT]),
                "counts": {name: len(graph[name]) for name in
                           ("nodes", "folders", "calls", "imports", "references", "requests", "framework", "dataRelations", "columnRelations")
                           if name in graph},
                "entries": [{**entry, "reference": self.reference(self.index.nodes[entry["id"]])}
                            for entry in graph["entries"][:40]],
                "warnings": graph["warnings"]}

    def search(self):
        term = self.value("q").strip().casefold()
        if not term:
            raise QueryError(400, "请提供搜索词 q")
        kind = self.value("kind")
        language = self.value("language")
        role = self.value("role")
        limit = self.number("limit", 20, 100)
        matches = [node for node in self.index.nodes.values() if (not kind or kind == node["kind"])
                   and (not language or language == node.get("language"))
                   and (not role or role == node.get("frameworkRole"))
                   and any(term in node.get(key, "").casefold() for key in ("name", "qualified", "path"))]
        matches.sort(key=lambda node: (node["qualified"].casefold() != term, node["name"].casefold() != term,
                                       node["qualified"].casefold(), node["id"]))
        return {"total": len(matches), "results": [{"node": node, "reference": self.reference(node)}
                                                   for node in matches[:limit]]}

    def evidence(self, node, line):
        return {"node": node["id"], "path": node["path"], "start": line, "end": line,
                "open": self.reference(node, line)["open"]}

    def evidence_at(self, node, span):
        evidence = self.evidence(node, span["line"])
        if "column" in span:
            evidence.update(column=span["column"], end=span["endLine"], endColumn=span["endColumn"])
        return evidence

    def edge(self, kind, site, distance):
        consumer = self.index.nodes[site.get("evidenceNode", site["source"])]
        evidence = self.evidence_at(consumer, site)
        result = {"source": site["target"], "target": site["source"], "kind": kind, "distance": distance,
                  "status": "candidate" if site.get("dynamic") else "resolved", "label": site.get("label", ""),
                  "analyzer": site.get("analyzer", self.index.analyzer["id"]), "evidence": evidence}
        if "refinement" in site:
            result["refinement"] = site["refinement"]
        query = self.index.nodes[site["target"]]
        if kind == "call" and query["kind"] == "query":
            result["query"] = {"dialect": query["dialect"], "evidence": self.evidence_at(query, query)}
            if model := query.get("ormModel"):
                definition = self.index.nodes[model]
                result["query"].update(orm=query["orm"], model=self.evidence(definition, definition["line"]))
        if binding := site.get("bridge"):
            definition = self.index.nodes[binding["node"]]
            evidence = self.evidence_at(definition, binding) if "endLine" in binding else {
                **self.evidence(definition, binding["line"]), "column": binding["column"]}
            result["bridge"] = {"kind": binding["kind"], "export": binding["export"],
                                "evidence": evidence}
            if binding["kind"] in {"pyo3", "node-api"}:
                result["bridge"]["implementation"] = self.evidence(query, query["line"])
        if route := site.get("route"):
            result["route"] = {"method": route["method"], "path": route["path"],
                               "evidence": self.evidence_at(self.index.nodes[route["node"]], route)}
            if "framework" in route:
                result["route"]["framework"] = route["framework"]
        if transport := site.get("transport"):
            result["transport"] = self.evidence_at(self.index.nodes[transport["source"]], transport)
        if routing := site.get("routing"):
            result["routing"] = [{**{key: step[key] for key in ("kind", "source", "target") if key in step},
                                  "evidence": self.evidence_at(self.index.nodes[step["node"]], step)} for step in routing]
        return result

    def relations(self, node):
        direction = self.value("direction", "both")
        kind = self.value("kind", "all")
        if (direction not in {"both", "dependencies", "dependents"}
                or kind not in {"all", "call", "import", "reference", "request", "render", "event", "route", "read", "write",
                                "column-read", "column-write", "lineage"}):
            raise QueryError(400, "direction 或 kind 无效")
        analyzer = self.value("analyzer")
        depth = self.number("depth", 1, 5)
        limit = self.number("limit", 40, 200)
        if kind == "lineage" and node["kind"] == "query":
            sites = [site for site in self.index.query_lineage[node["id"]]
                     if not analyzer or site["analyzer"] == analyzer]
            return self.neighborhood(node, [self.edge(kind, site, 1) for site in sites[:limit]], len(sites) > limit)
        lookups = []
        if direction != "dependents":
            lookups.append((self.index.outgoing, "target"))
        if direction != "dependencies":
            lookups.append((self.index.incoming, "source"))
        node_id = node["id"]
        queue = deque((node_id, 1, i) for i in range(len(lookups)))
        visited = {(node_id, i) for i in range(len(lookups))}
        taken = {}
        truncated = False
        while queue and not truncated:
            current, distance, lookup = queue.popleft()
            mapping, neighbor_key = lookups[lookup]
            for edge_kind, site in mapping.get(current, ()):
                if kind not in {"all", edge_kind}:
                    continue
                if analyzer and site.get("analyzer", self.index.analyzer["id"]) != analyzer:
                    continue
                key = (edge_kind, id(site))
                if key not in taken:
                    if len(taken) == limit:
                        truncated = True
                        break
                    taken[key] = self.edge(edge_kind, site, distance)
                other = (site[neighbor_key], lookup)
                if distance < depth and other not in visited:
                    visited.add(other)
                    queue.append((other[0], distance + 1, lookup))
        return self.neighborhood(node, list(taken.values()), truncated)

    def neighborhood(self, node, edges, truncated):
        ids = dict.fromkeys(key for edge in edges for key in (edge["source"], edge["target"]))
        return {"reference": self.reference(node), "edges": edges, "truncated": truncated,
                "nodes": [{"node": self.index.nodes[key], "reference": self.reference(self.index.nodes[key])}
                          for key in ids]}

    def resolve(self):
        revision = self.value("revision")
        if not self.value("project") or not revision:
            raise QueryError(400, "引用缺少项目或图谱版本")
        relocated = revision != self.index.identity["revision"]
        if relocated:
            key = self.value("path") or None, self.value("kind"), self.value("qualified")
            matches = self.index.references.get(key, ())
            if len(matches) != 1:
                raise QueryError(409, "图谱已刷新，无法唯一定位这条旧引用")
            node = matches[0]
        else:
            node = self.node()
        line = None
        if "path" in node:
            line = node["line"]
            if not relocated:
                lines = self.index.source_lines(node["path"])
                line = self.number("line", line, max(1, len(lines or ())))
        return {"node": node, "reference": self.reference(node, line), "line": line, "relocated": relocated}

    def respond(self, route):
        identity = self.index.identity
        if self.value("project", identity["id"]) != identity["id"]:
            raise QueryError(409, "当前工作台打开的是另一个项目")
        if route == "resolve":
            result = self.resolve()
        elif self.value("revision", identity["revision"]) != identity["revision"]:
            raise QueryError(409, "图谱已刷新，请重新查询或解析旧引用")
        elif route == "project":
            result = self.project()
        elif route == "search":
            result = self.search()
        elif route == "candidates":
            sites = self.index.candidates()
            limit = self.number("limit", 500, 2000)
            offset = self.number("offset", 1, max(1, len(sites))) - 1
            result = {"total": len(sites), "edges": [self.edge("call", site, 1) for site in sites[offset:offset + limit]]}
        elif route in {"node", "source", "relations", "dispatch", "metadata"}:
            node = self.node()
            if route == "metadata":
                result = {"modifiedAt": self.index.modified_at(node)}
            elif route == "node":
                unknown = self.index.graph["unknown"].get(node["id"], ())
                children = self.index.children.get(node["id"], ())
                limit = self.number("limit", 20, 100)
                offset = self.number("offset", 1, len(self.index.nodes)) - 1
                result = {"node": node, "reference": self.reference(node), "unresolvedCount": len(unknown),
                          "unresolved": list(unknown[:limit]), "childCount": len(children),
                          "children": [{"node": child, "reference": self.reference(child)}
                                       for child in children[offset:offset + limit]]}
            elif route == "source":
                if "path" not in node:
                    raise QueryError(404, "这个节点没有源码位置")
                lines = self.index.source_lines(node["path"])
                if lines is None:
                    raise QueryError(404, "无法读取当前文件源码")
                line = self.number("line", node["line"], max(1, len(lines)))
                result = {"reference": self.reference(node, line), "source": self.index.preview(node["id"], line, lines=lines)}
            elif route == "relations":
                result = self.relations(node)
            else:
                limit = self.number("limit", 40, 200)
                candidates = self.index.dispatch(node["id"])
                if candidates is None:
                    raise QueryError(400, "请选择支持调用候选分析的函数节点")
                result = self.neighborhood(node, [self.edge("call", site, 1) for site in candidates[:limit]],
                                           len(candidates) > limit)
        else:
            raise QueryError(404, "找不到分析接口")
        coverage = {"scope": self.index.graph["scope"]} if "scope" in self.index.graph else {}
        return {"apiVersion": 1, "project": identity, **coverage, **result}
