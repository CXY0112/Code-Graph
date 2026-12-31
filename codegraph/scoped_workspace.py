"""Build a source catalog immediately and compute relationships for a bounded view."""

import ast
import json
import posixpath
import re
import tokenize
from collections import OrderedDict, defaultdict, deque
from functools import lru_cache
from importlib.util import resolve_name
from io import BytesIO
from itertools import zip_longest
from pathlib import PurePosixPath
from threading import Lock
from uuid import uuid4

from . import cpp, database, frontend
from .analysis import ProjectIndex
from .indexer import MAX_FILE_BYTES, MAX_PROJECT_BYTES, source_paths
from .python_layout import project_layout
from .workspace import index_workspace


ADAPTERS = {
    "python": (frozenset({".py"}), 160),
    "web": (frontend.EXTENSIONS, 120),
    "cpp": (cpp.EXTENSIONS, 32),
    "database": (database.EXTENSIONS, 64),
}
ADAPTER_BY_SUFFIX = {suffix: kind for kind, (suffixes, _) in ADAPTERS.items() for suffix in suffixes}
WEB_IMPORT = re.compile(r"(?:\bfrom\s*|\bimport\s*(?:\(\s*)?|\brequire\s*\(\s*)['\"]([^'\"\r\n]+)['\"]")
CPP_INCLUDE = re.compile(r'^\s*#\s*include\s*"([^"]+)"', re.MULTILINE)
SERVER_NAMES = {"api", "router", "routers", "routes", "server", "backend", "handlers", "endpoints"}
WEB_CONTEXT_FILES = ("layout.tsx", "layout.jsx", "layout.ts", "layout.js", "next.config.ts", "next.config.js", "next.config.mjs", "next.config.cjs")
VIEW_CACHE = 4


def language_for(suffix, adapter):
    if adapter == "web":
        return "typescript" if suffix in frontend.TYPESCRIPT else "javascript"
    if adapter == "database":
        return "cypher" if suffix == ".cypher" else "sql"
    return adapter


class ScopedWorkspace:
    def __init__(self, root, *, frontend_scope=None):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("请选择项目目录")
        self.frontend_scope = frontend_scope
        self.web_root = (self.root / frontend_scope).resolve(strict=True) if frontend_scope else self.root
        if not self.web_root.is_dir() or not self.web_root.is_relative_to(self.root):
            raise ValueError("前端扫描目录必须位于项目内")
        self.generation = uuid4().hex
        self.lock = Lock()
        self.files = {}
        self.directories = defaultdict(list)
        self.directories["."] = []
        self.by_name = defaultdict(list)
        self.modules = None
        self.layout = project_layout(self.root)
        self.parse_dependencies = lru_cache(maxsize=800)(self.dependencies)
        self.web_paths = lru_cache(maxsize=128)(self.aliases)
        self.cache = OrderedDict()
        self.warnings = []
        for path in source_paths(self.root, ADAPTER_BY_SUFFIX, self.unreadable):
            name = path.relative_to(self.root).as_posix()
            relative = PurePosixPath(name)
            suffix = relative.suffix.lower()
            adapter = ADAPTER_BY_SUFFIX[suffix]
            self.files[name] = {"id": f"f:{name}", "kind": "file", "name": relative.name,
                                "qualified": name, "path": name, "line": 1, "end": 1,
                                "group": f"g:{relative.parts[0]}", "language": language_for(suffix, adapter),
                                "analysisState": "catalog"}
            self.by_name[relative.name].append(name)
            for parent in relative.parents:
                self.directories[parent.as_posix()].append(name)
        self.catalog = self.snapshot(None)

    def unreadable(self, error):
        relative = (self.root / error.filename).relative_to(self.root).as_posix()
        self.warnings.append(f"{relative}：目录无法读取")

    def checked_file(self, path):
        if path not in self.files:
            return None
        file = self.root / path
        try:
            resolved = file.resolve(strict=True)
            if resolved != file or not resolved.is_file():
                return None
            size = resolved.stat().st_size
            return (resolved, size) if size <= MAX_FILE_BYTES else None
        except (OSError, RuntimeError):
            return None

    def text(self, path):
        checked = self.checked_file(path)
        if checked is None:
            return None
        file, _ = checked
        try:
            with file.open("rb") as reader:
                raw = reader.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                return None
            encoding = tokenize.detect_encoding(BytesIO(raw).readline)[0] if file.suffix.lower() == ".py" else "utf-8-sig"
            return raw.decode(encoding)
        except (OSError, UnicodeError, LookupError, SyntaxError):
            return None

    def source_lines(self, path):
        text = self.text(path)
        return text.splitlines() if text is not None else None

    def module_parts(self, path):
        project, parts = self.layout(PurePosixPath(path).parts)
        stem = PurePosixPath(parts[-1]).stem
        module = parts[:-1] if stem == "__init__" else (*parts[:-1], stem)
        return project, ".".join(module), ".".join(parts[:-1])

    def python_dependencies(self, path, text):
        if self.modules is None:
            self.modules = defaultdict(list)
            for candidate in self.files:
                if candidate.lower().endswith(".py"):
                    project, module, _ = self.module_parts(candidate)
                    self.modules[project, module].append(candidate)
        try:
            tree = ast.parse(text, filename=path)
        except (SyntaxError, RecursionError, ValueError):
            return []
        project, _, package = self.module_parts(path)
        modules = []
        targets = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                try:
                    base = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module
                except ImportError:
                    continue
                if base:
                    modules.extend(f"{base}.{alias.name}" for alias in node.names)
                    modules.append(base)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value.lower().endswith(tuple(database.EXTENSIONS)):
                    candidate = self.relative(path, node.value)
                    if candidate in self.files:
                        targets.append(candidate)
        for module in modules:
            while module:
                matches = self.modules.get((project, module), ())
                if len(matches) == 1:
                    targets.append(matches[0])
                    break
                module = module.rpartition(".")[0]
        return targets

    def config_paths(self, path, visited):
        try:
            path = path.resolve(strict=True)
            if path in visited or not path.is_relative_to(self.web_root) or path.stat().st_size > 32_000:
                return None
            config = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, RuntimeError, UnicodeError, ValueError):
            return None
        if not isinstance(config, dict):
            return None
        prior = None
        extends = config.get("extends")
        if isinstance(extends, str) and extends.startswith(".") and len(visited) < 8:
            target = path.parent / extends
            prior = self.config_paths(target if target.suffix == ".json" else target.with_name(target.name + ".json"), {*visited, path})
        options = config.get("compilerOptions", {})
        if not isinstance(options, dict):
            return prior
        paths = options.get("paths")
        if not isinstance(paths, dict):
            return prior
        base = options.get("baseUrl", "")
        directory = (path.parent / base).resolve() if isinstance(base, str) else path.parent
        if not directory.is_relative_to(self.web_root):
            return None
        directory = directory.relative_to(self.root).as_posix()
        return [(pattern, tuple(posixpath.join(directory, target) for target in targets if isinstance(target, str)))
                for pattern, targets in paths.items() if isinstance(targets, list)]

    def aliases(self, directory):
        current = self.root / directory
        while current.is_relative_to(self.web_root):
            for name in ("tsconfig.json", "jsconfig.json"):
                paths = self.config_paths(current / name, set())
                if paths is not None:
                    return paths
            if current == self.web_root:
                break
            current = current.parent
        return []

    def web_targets(self, path, target):
        if target.startswith("."):
            yield self.relative(path, target)
            return
        for pattern, mappings in self.web_paths(PurePosixPath(path).parent.as_posix()):
            if pattern == target:
                yield from (posixpath.normpath(mapping) for mapping in mappings)
            elif pattern.count("*") == 1:
                before, after = pattern.split("*", 1)
                if target.startswith(before) and target.endswith(after) and len(target) >= len(before) + len(after):
                    middle = target[len(before):len(target) - len(after)]
                    yield from (posixpath.normpath(mapping.replace("*", middle, 1)) for mapping in mappings)

    @staticmethod
    def relative(path, target):
        return posixpath.normpath(posixpath.join(posixpath.dirname(path), target))

    def dependencies(self, path):
        text = self.text(path)
        if not text:
            return ()
        adapter = ADAPTER_BY_SUFFIX[PurePosixPath(path).suffix.lower()]
        if adapter == "python":
            return tuple(dict.fromkeys(self.python_dependencies(path, text)))
        if adapter == "web":
            matches = []
            for target in WEB_IMPORT.findall(text):
                for base in self.web_targets(path, target):
                    esm_stem = base[:-3] if base.endswith(".js") else base
                    candidates = (base, *(f"{esm_stem}{suffix}" for suffix in (".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs")),
                                  *(f"{base}/index{suffix}" for suffix in (".ts", ".tsx", ".js", ".jsx")))
                    match = next((item for item in candidates if item in self.files), None)
                    if match:
                        matches.append(match)
                        break
            return tuple(dict.fromkeys(matches))
        if adapter == "cpp":
            targets = []
            for target in CPP_INCLUDE.findall(text):
                relative = self.relative(path, target)
                if relative in self.files:
                    targets.append(relative)
                elif len(matches := self.by_name[PurePosixPath(target).name]) == 1:
                    targets.append(matches[0])
            return tuple(dict.fromkeys(targets))
        return ()

    def folder_order(self, directory):
        direct = []
        subdirs = defaultdict(list)
        prefix = "" if directory == "." else directory + "/"
        for path in self.directories[directory]:
            remainder = path[len(prefix):]
            child, separator, _ = remainder.partition("/")
            if separator:
                subdirs[child].append(path)
            else:
                direct.append(path)
        # Give each immediate child a share before filling the remaining view budget.
        yield from direct
        for batch in zip_longest(*subdirs.values()):
            yield from (path for path in batch if path is not None)

    def web_context(self, paths):
        parents = dict.fromkeys(parent for path in paths for parent in PurePosixPath(path).parents)
        for parent in parents:
            for file in WEB_CONTEXT_FILES:
                path = (parent / file).as_posix()
                if path in self.files:
                    yield path

    def select(self, anchor, depth):
        is_file = anchor.startswith("f:")
        name = anchor[2:]
        if is_file and name not in self.files or not is_file and name not in self.directories:
            raise ValueError("找不到要分析的文件或目录")
        area = [name] if is_file else self.directories[name]
        directory = PurePosixPath(name).parent.as_posix() if is_file else name
        neighbors = list(self.folder_order(directory))
        selected = {adapter: [] for adapter in ADAPTERS}
        sizes = dict.fromkeys(ADAPTERS, 0)
        accepted = set()
        skipped = set()

        def add(path, factor=1):
            if path in accepted or path in skipped:
                return False
            adapter = ADAPTER_BY_SUFFIX[PurePosixPath(path).suffix.lower()]
            if len(selected[adapter]) >= ADAPTERS[adapter][1] // factor:
                return False
            checked = self.checked_file(path)
            if checked is None or (adapter == "web" and not checked[0].is_relative_to(self.web_root)):
                skipped.add(path)
                return False
            if sizes[adapter] + checked[1] > MAX_PROJECT_BYTES:
                return False
            sizes[adapter] += checked[1]
            selected[adapter].append(path)
            accepted.add(path)
            return True

        if is_file:
            add(name)
        else:
            for path in neighbors:
                add(path, factor=2)
        for path in self.web_context(tuple(selected["web"])):
            add(path)
        expanded = set()

        def follow(seeds, hops):
            pending = deque((path, 0) for path in seeds)
            while pending:
                path, level = pending.popleft()
                if path in expanded or level >= hops:
                    continue
                expanded.add(path)
                for dependency in self.parse_dependencies(path):
                    if add(dependency):
                        pending.append((dependency, level + 1))

        follow(tuple(accepted) if is_file else [path for path in neighbors if path in accepted], depth)
        if is_file:
            for path in neighbors:
                if PurePosixPath(path).parent.as_posix() == directory:
                    add(path, factor=4)
        else:
            for path in neighbors:
                add(path)
        # A web view benefits from a bounded sample of local HTTP route declarations.
        if selected["web"]:
            route_files = []
            for path in self.files:
                parts = PurePosixPath(path)
                if parts.suffix.lower() != ".py" or "tests" in parts.parts:
                    continue
                if parts.stem in SERVER_NAMES or SERVER_NAMES.intersection(parts.parts[:-1]):
                    route_files.append((parts.stem not in {"app", "api", "main", "router", "routes", "server"}, len(parts.parts), path))
            for _, _, path in sorted(route_files):
                add(path, factor=4)
        follow([path for paths in selected.values() for path in paths], 1)
        return selected, len(area), sum(path in accepted for path in area), sum(path in skipped for path in area)

    def snapshot(self, result, scope=None):
        base = result.graph if result else {"name": self.root.name, "path": str(self.root), "nodes": [], "calls": [],
                                            "imports": [], "entries": [], "groups": [], "unknown": {}, "warnings": []}
        indexed = {node["id"]: {**node, **({"analysisState": "indexed"} if node["kind"] == "file" else {})}
                   for node in base["nodes"]}
        catalog = {item["id"]: dict(item) for item in self.files.values()}
        catalog.update(indexed)
        coverage = {"generation": self.generation, "catalogFiles": len(self.files), "indexedFiles": 0, "anchor": "", "depth": 0}
        if scope:
            coverage.update(scope)
        graph = {**base, "nodes": list(catalog.values()), "scope": coverage,
                 "warnings": [*self.warnings, *base["warnings"]]}
        analyzers = base.get("analyzers", [{"id": "catalog", "language": "catalog", "capabilities": ["source"]}])
        return ProjectIndex(graph, result.sources if result else {}, language=analyzers[0]["language"],
                            analyzer=analyzers[0]["id"], analyzers=analyzers, source_loader=self.source_lines,
                            method_candidates=result.method_candidates if result else None,
                            candidate_calls=result.candidate_calls if result else None,
                            python_sources=result.python_sources if result else None)

    def analyze(self, anchor, depth):
        key = anchor, depth
        if key not in self.cache:
            selected, total, covered, skipped = self.select(anchor, depth)
            result = index_workspace(self.root, frontend_scope=self.frontend_scope, selected=selected) if any(selected.values()) else None
            self.cache[key] = self.snapshot(result, {"anchor": anchor, "depth": depth,
                                                    "scopeFiles": total, "scopeIndexed": covered, "scopeSkipped": skipped,
                                                    "indexedFiles": len(result.sources) if result else 0})
            if len(self.cache) > VIEW_CACHE:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]
