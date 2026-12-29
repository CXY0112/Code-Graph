"""Index Python source without importing or running the project."""

from __future__ import annotations

import ast
import os
import tokenize
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .dispatch import InstanceCalls


IGNORED_DIRS = {"__pycache__", "node_modules", "venv", "env", "build", "dist", "site-packages"}
MAX_FILES = 2000
MAX_FILE_BYTES = 512_000
MAX_PROJECT_BYTES = 24_000_000
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class Scope:
    owner: str
    parent: Scope | None = None
    kind: str = "file"
    definition: ast.AST | None = None
    bindings: dict = field(default_factory=lambda: defaultdict(set))


@dataclass
class Source:
    path: str
    module: str
    package: str
    group: str
    lines: list[str]
    tree: ast.Module | None
    error: str = ""

    @property
    def id(self):
        return f"f:{self.path}"


@dataclass
class Project:
    graph: dict
    sources: dict[str, Source]
    nodes: dict[str, dict]
    instance_calls: InstanceCalls

    def dispatch(self, node_id: str):
        node = self.nodes.get(node_id)
        if not node or node["kind"] != "function":
            return None
        return self.instance_calls.related(node_id, node["name"])

    def preview(self, node_id: str, start: int | None = None):
        node = self.nodes.get(node_id)
        if not node or "path" not in node:
            return None
        source = self.sources[node["path"]]
        start = start or node["line"]
        start = min(max(1, start), max(1, len(source.lines)))
        end = min(start + 79, len(source.lines))
        if start == node["line"]:
            end = min(end, node["end"])
        return {"path": source.path, "start": start, "end": end,
                "total": len(source.lines), "lines": source.lines[start - 1:end]}


def is_link(path: Path):
    return path.is_symlink() or path.is_junction()


def discover(root: Path):
    paths = []
    warnings = []
    used_bytes = 0

    def unreadable(error):
        path = Path(error.filename).relative_to(root).as_posix()
        warnings.append(f"{path}：目录无法读取")

    for directory, folders, files in os.walk(root, onerror=unreadable):
        base = Path(directory)
        folders[:] = sorted(name for name in folders if not name.startswith(".")
                            and name not in IGNORED_DIRS and not is_link(base / name))
        for name in sorted(files):
            path = base / name
            if path.suffix != ".py" or name.startswith(".") or is_link(path):
                continue
            if len(paths) == MAX_FILES:
                warnings.append(f"已达到 {MAX_FILES} 个 Python 文件的扫描上限")
                return paths, warnings
            relative = path.relative_to(root).as_posix()
            try:
                size = path.stat().st_size
            except OSError:
                warnings.append(f"{relative}：文件无法读取")
                continue
            if size > MAX_FILE_BYTES:
                warnings.append(f"{relative}：文件超过 {MAX_FILE_BYTES // 1000} KB")
                continue
            if used_bytes + size > MAX_PROJECT_BYTES:
                warnings.append(f"{relative}：已达到项目源码读取上限")
                return paths, warnings
            paths.append(relative)
            used_bytes += size
    return paths, warnings


def load_sources(root: Path, paths: list[str]):
    pieces = {path: PurePosixPath(path).parts for path in paths}
    logical = {path: parts[1:] if parts[0] == "src" and len(parts) > 1 else parts
               for path, parts in pieces.items()}
    top_folders = {parts[0] for parts in logical.values() if len(parts) > 1}
    single_package = len(top_folders) == 1
    root_package = root.name if (root / "__init__.py").is_file() and root.name.isidentifier() else ""
    sources = {}

    for path, parts in sorted(logical.items()):
        stem = PurePosixPath(parts[-1]).stem
        package_file = stem == "__init__"
        module_parts = parts[:-1] if package_file else (*parts[:-1], stem)
        package = ".".join(parts[:-1])
        group_length = 2 if single_package and len(parts) > 2 else 1
        group = path
        if len(parts) > 1:
            group = "/".join(pieces[path][:group_length + (pieces[path][0] == "src")])
        lines = []
        tree = None
        error = ""
        try:
            with tokenize.open(root / path) as file:
                source_text = file.read()
            lines = source_text.splitlines()
            tree = ast.parse(source_text, filename=path)
        except SyntaxError as exc:
            error = f"第 {exc.lineno or 1} 行：{exc.msg}"
        except (OSError, UnicodeError, LookupError, RecursionError, ValueError):
            error = "文件无法读取或解析"
        module = ".".join(module_parts)
        if root_package and pieces[path][0] != "src":
            module = ".".join(part for part in (root_package, module) if part)
            package = ".".join(part for part in (root_package, package) if part)
        sources[path] = Source(path, module, package, group, lines, tree, error)
    return sources


def is_main_guard(node):
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return False
    test = node.test
    if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return False
    for name, value in ((test.left, test.comparators[0]), (test.comparators[0], test.left)):
        if isinstance(name, ast.Name) and name.id == "__name__":
            return isinstance(value, ast.Constant) and value.value == "__main__"
    return False


class Collector(ast.NodeVisitor):
    def __init__(self, source: Source, nodes: dict):
        self.source = source
        self.nodes = nodes
        self.scope = Scope(source.id, definition=source.tree)
        self.root_scope = self.scope
        self.scopes = {source.id: self.scope}
        self.calls = []
        self.imports = []
        self.pending_guards = []
        self.in_main = False

    def bind(self, name, kind="unknown", target=""):
        self.scope.bindings[name].add((kind, target))

    def definition(self, node, kind):
        previous = self.scope
        parent_node = self.nodes[previous.owner]
        qualified = f"{parent_node['qualified']}.{node.name}"
        node_id = f"s:{self.source.path}:{node.lineno}:{node.col_offset}"
        signature = f"class {node.name}"
        if kind == "function":
            signature = f"{node.name}({ast.unparse(node.args)})"
            if isinstance(node, ast.AsyncFunctionDef):
                signature = f"async {signature}"
            if node.returns:
                signature += f" -> {ast.unparse(node.returns)}"
        elif node.bases or node.keywords:
            arguments = [ast.unparse(value) for value in [*node.bases, *node.keywords]]
            signature += f"({', '.join(arguments)})"
        self.nodes[node_id] = {
            "id": node_id, "kind": kind, "name": node.name, "qualified": qualified,
            "path": self.source.path, "line": node.lineno, "end": node.end_lineno,
            "parent": previous.owner, "group": parent_node["group"], "signature": signature,
            "doc": doc_summary(node),
        }
        self.bind(node.name, "symbol", node_id)
        self.scope = Scope(node_id, previous, kind, node)
        self.scopes[node_id] = self.scope
        if kind == "function":
            args = node.args
            parameters = [*args.posonlyargs, *args.args, *args.kwonlyargs]
            parameters.extend(arg for arg in (args.vararg, args.kwarg) if arg)
            for arg in parameters:
                self.bind(arg.arg)
            positional = [*args.posonlyargs, *args.args]
            has_static_decorator = any(ast.unparse(item) == "staticmethod" for item in node.decorator_list)
            if previous.kind == "class" and positional and not has_static_decorator:
                receiver = positional[0].arg
                if receiver in {"self", "cls"}:
                    self.scope.bindings[receiver] = {("receiver", previous.owner)}
        self.visit_statements(node.body)
        self.scope = previous

    def visit_statements(self, statements):
        for statement in statements:
            self.visit(statement)

    def visit_FunctionDef(self, node):
        self.definition(node, "function")

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        self.definition(node, "class")

    def visit_Call(self, node):
        self.calls.append((self.scope, node, self.in_main and self.scope is self.root_scope))
        self.generic_visit(node)

    def visit_If(self, node):
        if self.scope is not self.root_scope or not is_main_guard(node):
            self.generic_visit(node)
            return
        self.pending_guards.append(node.lineno)
        previous = self.in_main
        self.in_main = True
        self.visit_statements(node.body)
        self.in_main = previous
        self.visit_statements(node.orelse)

    def visit_Import(self, node):
        for alias in node.names:
            self.imports.append((alias.name, node.lineno))
            name = alias.asname or alias.name.split(".")[0]
            self.bind(name, "module", alias.name if alias.asname else name)

    def visit_ImportFrom(self, node):
        module = node.module or ""
        if node.level:
            package = self.source.package.split(".") if self.source.package else []
            if node.level > len(package):
                for alias in node.names:
                    self.bind(alias.asname or alias.name)
                return
            prefix = package[:len(package) - node.level + 1]
            module = ".".join([*prefix, *([module] if module else [])])
        for alias in node.names:
            if alias.name == "*":
                self.imports.append((module, node.lineno))
                continue
            qualified = f"{module}.{alias.name}" if module else alias.name
            self.imports.append((qualified, node.lineno))
            self.bind(alias.asname or alias.name, "imported", qualified)

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.bind(node.id)

    def visit_Global(self, node):
        for name in node.names:
            self.bind(name)

    visit_Nonlocal = visit_Global

    def visit_ExceptHandler(self, node):
        if node.name:
            self.bind(node.name)
        self.generic_visit(node)

    def visit_MatchAs(self, node):
        if node.name:
            self.bind(node.name)
        self.generic_visit(node)

    visit_MatchStar = visit_MatchAs

    def visit_MatchMapping(self, node):
        if node.rest:
            self.bind(node.rest)
        self.generic_visit(node)

    def visit_Lambda(self, _node):
        # Lambda and comprehension scopes need separate analysis to avoid false bindings.
        pass

    visit_ListComp = visit_Lambda
    visit_SetComp = visit_Lambda
    visit_DictComp = visit_Lambda
    visit_GeneratorExp = visit_Lambda


def doc_summary(node):
    doc = ast.get_docstring(node) or ""
    return doc.split("\n\n", 1)[0].replace("\n", " ")[:260]


def lookup(scope, name):
    while scope:
        if name in scope.bindings:
            return scope.bindings[name]
        parent = scope.parent
        while parent and parent.kind == "class":
            parent = parent.parent
        scope = parent
    return ()


class Resolver:
    def __init__(self, collectors):
        self.modules = defaultdict(list)
        self.scopes = {}
        for collector in collectors:
            self.modules[collector.source.module].append(collector)
            self.scopes.update(collector.scopes)

    def module(self, name):
        matches = self.modules.get(name, ())
        return matches[0] if len(matches) == 1 else None

    def reference(self, bindings, attrs, visited):
        if len(bindings) != 1:
            return None
        kind, target = next(iter(bindings))
        key = (kind, target, tuple(attrs))
        if key in visited:
            return None
        visited.add(key)
        if kind in {"module", "imported"}:
            return self.qualified(".".join([target, *attrs]), visited)
        if kind in {"symbol", "receiver"} and attrs:
            scope = self.scopes[target]
            if scope.kind == "class":
                return self.reference(scope.bindings.get(attrs[0], ()), attrs[1:], visited)
        if kind == "symbol" and not attrs:
            return target
        return None

    def qualified(self, name, visited=None):
        parts = name.split(".")
        for end in range(len(parts) - 1, 0, -1):
            module = self.module(".".join(parts[:end]))
            if module:
                bindings = module.root_scope.bindings.get(parts[end], ())
                return self.reference(bindings, parts[end + 1:], set() if visited is None else visited)
        return None

    def resolve_call(self, scope, expression):
        attrs = []
        while isinstance(expression, ast.Attribute):
            attrs.append(expression.attr)
            expression = expression.value
        if isinstance(expression, ast.Name):
            return self.reference(lookup(scope, expression.id), attrs[::-1], set())
        return None

    def resolve_import(self, name):
        while name:
            module = self.module(name)
            if module:
                return module.source.id
            name = name.rpartition(".")[0]
        return None


def configured_entries(root, resolver):
    path = root / "pyproject.toml"
    if is_link(path):
        return []
    try:
        with path.open("rb") as file:
            project = tomllib.load(file).get("project", {})
    except (OSError, ValueError):
        return []
    scripts = project.get("scripts", {}) if isinstance(project, dict) else {}
    if not isinstance(scripts, dict):
        return []
    entries = []
    for name, value in sorted(scripts.items()):
        if isinstance(value, str) and ":" in value:
            target = resolver.qualified(value.replace(":", ".", 1))
            if target:
                entries.append({"id": target, "label": name, "reason": "pyproject.toml · project.scripts"})
    return entries


def extract_relationships(collectors, nodes, resolver, instance_calls):
    calls = []
    imports = []
    unknown = defaultdict(list)
    entries = []
    for collector in collectors:
        file_id = collector.source.id
        for name, line in collector.imports:
            target = resolver.resolve_import(name)
            if target and target != file_id:
                imports.append({"source": file_id, "target": target, "line": line})
        guard_targets = set()
        for scope, call, in_main in collector.calls:
            target = resolver.resolve_call(scope, call.func)
            if target is None:
                target = next(iter(instance_calls.methods(scope, call)), None)
            label = ast.unparse(call.func)[:160]
            if target:
                calls.append({"source": scope.owner, "target": target, "line": call.lineno, "label": label})
                if in_main:
                    guard_targets.add(target)
            else:
                unknown[scope.owner].append({"line": call.lineno, "label": label})
                instance_calls.remember(scope, call, label)
        if collector.source.path.endswith("/__main__.py") or collector.source.path == "__main__.py":
            entries.append({"id": file_id, "label": collector.source.path, "reason": "Python 模块入口"})
        for target in sorted(guard_targets):
            entries.append({"id": target, "label": nodes[target]["qualified"], "reason": "__main__ 保护块内的调用"})
        if collector.pending_guards and not guard_targets:
            entries.append({"id": file_id, "label": collector.source.path, "reason": "__main__ 保护块"})
    return calls, imports, unknown, entries


def aggregate_groups(nodes, calls, imports):
    edges = defaultdict(Counter)
    for kind, relationships in (("calls", calls), ("imports", imports)):
        for edge in relationships:
            source = nodes[edge["source"]]["group"]
            target = nodes[edge["target"]]["group"]
            if source != target:
                edges[source, target][kind] += 1
    return [{"source": source, "target": target, "calls": counts["calls"], "imports": counts["imports"]}
            for (source, target), counts in sorted(edges.items())]


def index_project(root: Path):
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("请选择 Python 项目目录")
    paths, warnings = discover(root)
    sources = load_sources(root, paths)
    nodes = {}
    groups = {}
    collectors = []
    for source in sources.values():
        group_id = f"g:{source.group}"
        group = groups.setdefault(group_id, {
            "id": group_id, "kind": "group", "name": source.group or "项目根目录", "files": [],
        })
        group["files"].append(source.id)
        nodes[source.id] = {
            "id": source.id, "kind": "file", "name": PurePosixPath(source.path).name,
            "qualified": source.module or PurePosixPath(source.path).stem,
            "path": source.path, "line": 1, "end": len(source.lines), "parent": group_id,
            "group": group_id, "doc": doc_summary(source.tree) if source.tree else "",
            "error": source.error,
        }
        if source.tree is not None:
            collector = Collector(source, nodes)
            try:
                collector.visit(source.tree)
            except RecursionError:
                for node_id in collector.scopes:
                    if node_id != source.id:
                        nodes.pop(node_id, None)
                nodes[source.id]["error"] = "语法嵌套过深，无法提取结构"
                continue
            collectors.append(collector)
    resolver = Resolver(collectors)
    instance_calls = InstanceCalls(resolver)
    calls, imports, unknown, detected_entries = extract_relationships(collectors, nodes, resolver, instance_calls)
    entries = {}
    for entry in [*configured_entries(root, resolver), *detected_entries]:
        entries.setdefault(entry["id"], entry)
    graph = {
        "name": root.name or str(root), "path": str(root),
        "groups": sorted(groups.values(), key=lambda item: item["name"]),
        "nodes": list(nodes.values()), "calls": calls, "imports": imports,
        "groupEdges": aggregate_groups(nodes, calls, imports),
        "entries": list(entries.values()), "unknown": dict(unknown),
        "warnings": warnings,
    }
    return Project(graph, sources, nodes, instance_calls)
