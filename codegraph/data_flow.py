"""Collect Python data accesses whose identity can be tied to source evidence."""

import ast
import json
import ntpath
import os
import posixpath
from collections import defaultdict


def expression_parts(expression):
    attributes = []
    while isinstance(expression, ast.Attribute):
        attributes.append(expression.attr)
        expression = expression.value
    if isinstance(expression, ast.Name):
        return expression.id, attributes[::-1]
    return "", []


def accesses(collectors, resolver, nodes):
    declarations = {}
    for collector in collectors:
        for name, line in collector.data_definitions.items():
            declarations[collector.source.id, name] = (collector, line)

    def binding(collector, scope, name, attrs):
        while scope:
            if name in scope.globals or scope is collector.root_scope and (scope.owner, name) in declarations:
                return (collector.source.id, name) if not attrs else None
            matches = scope.bindings.get(name, ())
            if matches:
                if len(matches) != 1:
                    return None
                kind, qualified = next(iter(matches))
                if kind not in {"imported", "module"}:
                    return None
                module_name, _, member = ".".join([qualified, *attrs]).rpartition(".")
                module = resolver.module(module_name, collector.source.project)
                return (module.source.id, member) if module else None
            scope = scope.parent
            while scope and scope.kind == "class":
                scope = scope.parent
        return None

    resources = {}
    sites = {}

    def add(key, label, subtype, owner, line, scope, expression, direction):
        node_id = "data:" + json.dumps(key, ensure_ascii=False, separators=(",", ":"))
        file = nodes[owner.source.id]
        resources.setdefault(node_id, {"id": node_id, "kind": "data", "name": label,
                                       "qualified": f"{file['qualified']}.{label}" if subtype != "file-resource" else label,
                                       "namespace": key[1] if subtype == "file-resource" else file["path"],
                                       "subtype": subtype, "path": file["path"], "line": line, "end": line,
                                       "parent": file["id"], "group": file["group"]})
        source, target = (scope.owner, node_id) if direction == "read" else (node_id, scope.owner)
        key = direction, source, target, expression.lineno, expression.col_offset
        sites[key] = {"source": source, "target": target, "evidenceNode": scope.owner,
                      "kind": direction, "line": expression.lineno, "column": expression.col_offset,
                      "endLine": expression.end_lineno, "endColumn": expression.end_col_offset,
                      "label": label, "analyzer": "python-ast"}

    for collector in collectors:
        for scope, expression, augmented in collector.data_accesses:
            base = expression.value if isinstance(expression, ast.Subscript) else expression
            name, attrs = expression_parts(base)
            key = binding(collector, scope, name, attrs)
            if key not in declarations:
                continue
            owner, line = declarations[key]
            label = key[1]
            subtype = "constant" if label.isupper() else "variable"
            if isinstance(expression, ast.Subscript) and isinstance(expression.slice, ast.Constant):
                field = expression.slice.value
                if type(field) in (int, str):
                    key = (*key, field)
                    label += f"[{field!r}]"
                    subtype = "field"
                    initializer = owner.data_fields.get((key[1], field))
                    if initializer is not None:
                        line = initializer.lineno
                        add(key, label, subtype, owner, line, owner.root_scope, initializer, "write")
            if isinstance(expression.ctx, ast.Load) or augmented:
                add(key, label, subtype, owner, line, scope, expression, "read")
            if isinstance(expression.ctx, ast.Store):
                add(key, label, subtype, owner, line, scope, expression, "write")

        for scope, call, _ in collector.calls:
            if not isinstance(call.func, ast.Name) or call.func.id != "open" or not call.args:
                continue
            check = scope
            while check and "open" not in check.bindings:
                check = check.parent
            if check:
                continue
            target = call.args[0]
            mode = next((keyword.value for keyword in call.keywords if keyword.arg == "mode"),
                        call.args[1] if len(call.args) > 1 else ast.Constant("r"))
            if not isinstance(target, ast.Constant) or not isinstance(target.value, str) or not target.value:
                continue
            if not isinstance(mode, ast.Constant) or not isinstance(mode.value, str):
                continue
            flags = set(mode.value)
            if (len(flags & set("rwax")) != 1 or flags - set("rwaxbt+") or {"b", "t"} <= flags
                    or len(flags) != len(mode.value)):
                continue
            path = target.value
            windows = os.name == "nt" or bool(ntpath.splitdrive(path)[0])
            normal = ntpath if windows else posixpath
            resource = normal.normcase(normal.normpath(path))
            project = "" if normal.isabs(path) and (not windows or ntpath.splitdrive(path)[0]) else collector.source.project
            key = ("file-resource", project, resource)
            if "r" in mode.value or "+" in mode.value:
                add(key, resource, "file-resource", collector, call.lineno, scope, call, "read")
            if any(flag in mode.value for flag in "wax+"):
                add(key, resource, "file-resource", collector, call.lineno, scope, call, "write")

    # Keep shared symbols and concrete external resources in the graph.
    actors = defaultdict(set)
    for site in sites.values():
        data = site["target"] if site["kind"] == "read" else site["source"]
        actors[data].add(site["evidenceNode"])
    visible = {key for key, node in resources.items() if node["subtype"] == "file-resource" or len(actors[key]) > 1}
    nodes.update((key, resources[key]) for key in resources if key in visible)
    return [edge for edge in sites.values() if edge["source"] in visible or edge["target"] in visible]
