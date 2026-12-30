"""Resolve statically identifiable browser requests to Python route declarations."""

import ast
import re
from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import urlsplit


METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}


def imports_from(tree, module, symbol):
    return {alias.asname or alias.name for stmt in tree.body if isinstance(stmt, ast.ImportFrom)
            and stmt.module == module and stmt.level == 0 for alias in stmt.names if alias.name == symbol}


def is_self_path(expression):
    return (isinstance(expression, ast.Attribute) and expression.attr == "path"
            and isinstance(expression.value, ast.Name) and expression.value.id == "self")


class ServerRoutes(ast.NodeVisitor):
    def __init__(self, splitters):
        self.splitters = splitters
        self.urls = set()
        self.routes = []

    def scan_body(self, body):
        for stmt in body:
            self.visit(stmt)

    def visit_FunctionDef(self, node):
        # A nested dispatch helper has its own local URL bindings.
        previous = self.urls
        self.urls = set()
        self.scan_body(node.body)
        self.urls = previous

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node):
        value = node.value
        split = (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                 and value.func.id in self.splitters and len(value.args) == 1 and is_self_path(value.args[0]))
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.urls.discard(target.id)
                if split:
                    self.urls.add(target.id)

    def visit_If(self, node):
        test = node.test
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq):
            left, right = test.left, test.comparators[0]
            for expression, value in ((left, right), (right, left)):
                parsed_path = (isinstance(expression, ast.Attribute) and expression.attr == "path"
                               and isinstance(expression.value, ast.Name) and expression.value.id in self.urls)
                if (parsed_path or is_self_path(expression)) and isinstance(value, ast.Constant) and isinstance(value.value, str):
                    self.routes.append((value.value, value))
        self.generic_visit(node)


def server_definitions(python):
    for source in python.python_sources.values():
        if source.tree is None:
            continue
        tree = source.tree
        servers = imports_from(tree, "http.server", "BaseHTTPRequestHandler")
        servers.update(imports_from(tree, "http.server", "SimpleHTTPRequestHandler"))
        if not servers:
            continue
        functions = {node["line"]: node for node in python.functions_by_file.get(source.id, ())}
        splitters = imports_from(tree, "urllib.parse", "urlsplit")
        for cls in ast.walk(tree):
            if not isinstance(cls, ast.ClassDef) or not any(isinstance(base, ast.Name) and base.id in servers
                                                            for base in cls.bases):
                continue
            for handler in cls.body:
                if not isinstance(handler, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                method = handler.name.removeprefix("do_")
                if not handler.name.startswith("do_") or method not in METHODS or handler.lineno not in functions:
                    continue
                visitor = ServerRoutes(splitters)
                visitor.scan_body(handler.body)
                for route, location in visitor.routes:
                    target = functions[handler.lineno]["id"]
                    yield {"method": method, "path": route, "target": target, "framework": "http.server",
                           **position(target, location)}


def position(node, location):
    return {"node": node, "line": location.lineno, "column": location.col_offset,
            "endLine": location.end_lineno, "endColumn": location.end_col_offset}


def string_value(expression):
    return expression.value if isinstance(expression, ast.Constant) and isinstance(expression.value, str) else None


def keyword(expression, name, default=None):
    return next((item.value for item in expression.keywords if item.arg == name), default)


def join_path(prefix, path):
    return prefix.rstrip("/") + path if path else prefix or "/"


def import_bindings(source):
    bindings = {}
    for stmt in source.tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                simple = alias.name.split(".")[0]
                bindings[alias.asname or simple] = alias.name if alias.asname else simple
        if isinstance(stmt, ast.ImportFrom):
            package = source.package.split(".") if source.package else []
            if stmt.level > len(package):
                continue
            parts = package[:len(package) - stmt.level + 1] if stmt.level else []
            parts += [stmt.module] if stmt.module else []
            for alias in stmt.names:
                bindings[alias.asname or alias.name] = ".".join([*parts, alias.name])
    return bindings


@dataclass
class Router:
    app: bool
    prefix: str
    endpoints: list = field(default_factory=list)
    includes: list = field(default_factory=list)


def fastapi_definitions(python):
    routers = {}
    for source in python.python_sources.values():
        if source.tree is None:
            continue
        apps = imports_from(source.tree, "fastapi", "FastAPI")
        factories = apps | imports_from(source.tree, "fastapi", "APIRouter")
        if not factories:
            continue
        local = {}
        for stmt in source.tree.body:
            value = stmt.value if isinstance(stmt, (ast.Assign, ast.AnnAssign)) else None
            if not isinstance(value, ast.Call) or not isinstance(value.func, ast.Name) or value.func.id not in factories:
                continue
            app = value.func.id in apps
            prefix = "" if app else string_value(keyword(value, "prefix", ast.Constant("")))
            if prefix is None:
                continue
            for target in stmt.targets if isinstance(stmt, ast.Assign) else (stmt.target,):
                if isinstance(target, ast.Name):
                    local[target.id] = Router(app, prefix)
                    routers[source.project, f"{source.module}.{target.id}"] = local[target.id]
        if not local:
            continue

        bindings = import_bindings(source)
        functions = {node["line"]: node["id"] for node in python.functions_by_file.get(source.id, ())}
        for stmt in source.tree.body:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                call = stmt.value
                if (isinstance(call.func, ast.Attribute) and call.func.attr == "include_router"
                        and isinstance(call.func.value, ast.Name) and call.func.value.id in local and call.args
                        and isinstance(call.args[0], (ast.Name, ast.Attribute))):
                    alias, _, suffix = ast.unparse(call.args[0]).partition(".")
                    qualified = bindings.get(alias, f"{source.module}.{alias}")
                    prefix = string_value(keyword(call, "prefix", ast.Constant("")))
                    if prefix is not None:
                        reference = (source.project, qualified + ("." + suffix if suffix else ""))
                        local[call.func.value.id].includes.append((reference, prefix, position(source.id, call)))
            if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) or stmt.lineno not in functions:
                continue
            target = functions[stmt.lineno]
            for decorator in stmt.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                receiver = decorator.func.value
                method = decorator.func.attr.upper()
                if not isinstance(receiver, ast.Name) or receiver.id not in local or method not in METHODS:
                    continue
                location = decorator.args[0] if decorator.args else keyword(decorator, "path")
                route = string_value(location)
                if route is not None:
                    local[receiver.id].endpoints.append({"method": method, "path": route, "target": target,
                                                       "framework": "FastAPI", **position(target, location)})

    def mounted(key, prefix, evidence, active):
        if key in active or key not in routers:
            return
        router = routers[key]
        prefix = join_path(prefix, router.prefix) if router.prefix else prefix
        for endpoint in router.endpoints:
            yield {**endpoint, "path": join_path(prefix, endpoint["path"]), "routing": evidence}
        for child, mount, location in router.includes:
            if child in routers and not routers[child].app:
                segment = join_path(prefix, mount) if mount else prefix
                edge = {"kind": "include_router", **location}
                yield from mounted(child, segment, [*evidence, edge], active | {key})

    for key, router in routers.items():
        if router.app:
            yield from mounted(key, "", [], set())


def request_path(value):
    if not value.startswith("/") or value.startswith("//") or "\\" in value or any(char.isspace() for char in value):
        return None
    return urlsplit(value).path


def parameter(segment):
    return bool(re.fullmatch(r"\{[^{}]+\}|\[[^\[\]]+\]", segment))


def specificity(pattern, path):
    expected = pattern.split("/")[1:]
    actual = path.split("/")[1:]
    scores = []
    for index, segment in enumerate(expected):
        if segment.startswith("[[...") and segment.endswith("]]"):
            return (*scores, 0)
        if segment.startswith("[...") and segment.endswith("]"):
            return (*scores, 0) if index < len(actual) else None
        if index >= len(actual):
            return None
        if parameter(segment):
            scores.append(1)
        elif segment == actual[index] and not parameter(actual[index]):
            scores.append(2)
        else:
            return None
    return (*scores, 3) if len(expected) == len(actual) else None


def best_matches(routes, method, path):
    ranked = [(rank, route) for route in routes.get(method, ())
              if (rank := specificity(route["path"], path)) is not None]
    best = max((rank for rank, _ in ranked), default=None)
    return {(route["target"], route["path"]): route for rank, route in ranked if rank == best}.values()


def rewrite_path(path, rule):
    source, target = rule["source"], rule["target"]
    if source.endswith("/:path*") and target.endswith("/:path*"):
        before = source.removesuffix("/:path*")
        after = target.removesuffix("/:path*")
        if path == before or path.startswith(before + "/"):
            return after + path[len(before):]
    return target if path == source else None


def connect(python, web):
    if not web.requests:
        return []
    routes = defaultdict(list)
    for route in (*server_definitions(python), *fastapi_definitions(python)):
        if route["path"] == request_path(route["path"]):
            routes[route["method"]].append(route)
    handlers = defaultdict(lambda: defaultdict(list))
    for handler in web.handlers:
        handlers[handler["application"]][handler["method"]].append({**handler, "framework": "Next.js"})
    rewrites = defaultdict(list)
    for rule in web.rewrites:
        rewrites[rule["application"]].append(rule)
    matches = []
    for request in web.requests:
        method = request.get("method")
        path = request_path(request["route"])
        if path is None or method not in METHODS:
            continue
        application = request.get("application")
        destinations = best_matches(handlers[application], method, path)
        forward = []
        if not destinations:
            backend = path
            for rule in rewrites[application]:
                if (rewritten := rewrite_path(path, rule)) is not None:
                    backend = rewritten
                    forward = [{"kind": "rewrite", **rule}]
                    break
            destinations = best_matches(routes, method, backend)
        for destination in destinations:
            route = {key: value for key, value in destination.items() if key not in {"routing", "target", "application"}}
            matches.append({
                **request, "target": destination["target"], "label": f"{method} {path}", "analyzer": "http-route",
                "dynamic": (len(destinations) > 1 or request.get("conditional", False) or "{parameter}" in path
                            or bool(request.get("next") and route["framework"] != "Next.js" and not forward)),
                "route": route, "routing": [*forward, *destination.get("routing", ())],
            })
    return matches
