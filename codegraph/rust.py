"""Index local Rust source with rust-analyzer and retain cross-language evidence."""

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath, Path
from tempfile import TemporaryDirectory
import os
import shutil

from .indexer import MAX_FILE_BYTES
from .lsp import LanguageServer, LanguageServerError, Symbols, source_range
from .rust_bindings import bindings
from .rust_project import CargoLayout
from .rust_python import scripts, tokens


EXTENSIONS = frozenset({".rs"})
MAX_FILES = 64
MAX_FUNCTIONS = 100
MAX_NEIGHBORS = 24
MAX_IMPORTS = 140
MAX_MACROS = 24
KINDS = {5: "type", 6: "function", 8: "variable", 10: "type", 11: "type", 12: "function",
         13: "variable", 14: "variable", 23: "type"}
NAME = "rust-analyzer"


@dataclass
class RustIndex:
    nodes: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    imports: list = field(default_factory=list)
    references: list = field(default_factory=list)
    bindings: dict = field(default_factory=dict)
    coverage: dict = field(default_factory=dict)
    profile: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    active: bool = False
    version: str | None = None

    def analyzer(self):
        capabilities = ["source", "definitions", "calls", "references", "imports"] if self.active else ["source"]
        descriptor = {"id": NAME, "language": "rust", "available": self.active, "capabilities": capabilities}
        if self.version:
            descriptor["version"] = self.version
        return descriptor


def executable():
    return shutil.which(os.environ.get("CODEGRAPH_RUST_ANALYZER") or NAME)


def document(root, path, index, *, allow_generated=False):
    file = root / path
    file_id = f"f:{path}"
    parts = PurePosixPath(path)
    generated = "target" in parts.parts
    if file_id in index.nodes or (generated and (not allow_generated or "out" not in parts.parts or "build" not in parts.parts)):
        return None
    try:
        if file.resolve(strict=True) != file or file.stat().st_size > MAX_FILE_BYTES:
            return None
        text = file.read_text(encoding="utf-8-sig")
        error = ""
    except (OSError, UnicodeError, RuntimeError):
        text = None
        error = "无法读取 Rust 源码"
    lines = text.splitlines() if text is not None else []
    index.sources[path] = lines
    index.nodes[file_id] = {"id": file_id, "kind": "file", "language": "rust", "name": parts.name, "qualified": path,
                             "path": path, "line": 1, "end": len(lines), "parent": None, "doc": "",
                             "group": f"g:{parts.parts[0]}", "error": error}
    if generated:
        index.nodes[file_id]["generated"] = True
    return text


def port(uri, selection):
    return {"textDocument": {"uri": uri}, "position": selection}


def edge(index, caller, target, span):
    return {"source": caller["id"], "target": target["id"], "analyzer": NAME, "label": target["name"],
            **source_range(index.sources[caller["path"]], span)}


def item_location(item):
    return item.get("targetUri", item.get("uri")), item.get("targetSelectionRange", item.get("selectionRange", item.get("range")))


class RustSession:
    def __init__(self, server, root, index, documents, *, trusted=False):
        self.server = server
        self.root = root
        self.index = index
        self.documents = documents
        self.symbols = Symbols(root, index, "rust", KINDS)
        self.indexed_files = set()
        self.neighbors = set()
        self.neighbor_limit = False
        self.trusted = trusted
        self.expansions = {}

    def open(self, path, text):
        self.server.notify("textDocument/didOpen", {"textDocument": {"uri": (self.root / path).as_uri(),
                           "languageId": "rust", "text": text, "version": 1}})

    def inspect(self, path):
        if path in self.indexed_files:
            return
        uri = (self.root / path).as_uri()
        file = self.index.nodes[f"f:{path}"]
        for symbol in self.server.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}) or ():
            self.symbols.add(file, uri, symbol, file["id"])
        self.symbols.sort_spans(path)
        self.indexed_files.add(path)

    def add_neighbor(self, uri):
        path = self.symbols.path(uri) if uri else None
        if not path or not path.lower().endswith(".rs"):
            return None
        if path not in self.indexed_files:
            if len(self.neighbors) >= MAX_NEIGHBORS:
                self.neighbor_limit = True
                return None
            if path in self.documents:
                self.inspect(path)
            elif (text := document(self.root, path, self.index, allow_generated=self.trusted)) is not None:
                self.neighbors.add(path)
                self.documents[path] = text
                self.open(path, text)
                self.inspect(path)
        return path if path in self.indexed_files else None

    def target(self, item, *, allow_macro=False):
        uri, span = item_location(item)
        path = self.add_neighbor(uri) if span else None
        if path:
            node = self.symbols.defined_at(uri, span)
            if node is None and self.trusted and allow_macro and item.get("name"):
                node = self.macro_function(uri, path, span, item)
            return node or self.index.nodes[f"f:{path}"]
        return None

    def macro_function(self, uri, path, span, item):
        start = span["start"]
        line, column = start["line"], start["character"]
        lines = self.index.sources[path]
        if line >= len(lines):
            return None
        text = lines[line].encode("utf-16-le")[2 * column:].decode("utf-16-le", errors="ignore")
        syntax = [word for word, _, _ in tokens(text)]
        if "!" not in syntax or not syntax[0].isidentifier():
            return None
        separator = syntax.index("!")
        if (separator % 2 != 1 or any(word != "::" for word in syntax[1:separator:2])
                or next(iter(syntax[separator + 1:]), "") not in {"(", "[", "{"}):
            return None
        key = uri, line, column
        if key not in self.expansions:
            if len(self.expansions) >= MAX_MACROS:
                return None
            result = self.server.request("rust-analyzer/expandMacro", port(uri, start)) or {}
            expansion = result.get("expansion", "")
            words = [word for word, _, _ in tokens(expansion)] if len(expansion) <= MAX_FILE_BYTES else []
            self.expansions[key] = {name for word, name in zip(words, words[1:]) if word == "fn"}
        name = item["name"]
        if name not in self.expansions[key]:
            return None
        file = self.index.nodes[f"f:{path}"]
        node_id = f"rust-macro:{path}:{line + 1}:{column}:{name}"
        return self.index.nodes.setdefault(node_id, {"id": node_id, "kind": "function", "language": "rust",
            "name": name, "qualified": name, "path": path, "line": line + 1, "end": span["end"]["line"] + 1,
            "parent": file["id"], "group": file["group"], "signature": item.get("detail", ""),
            "doc": "此函数由过程宏生成，源码位置指向宏调用。", "macroGenerated": True})

    def relations(self, functions):
        calls = {}
        references = {}
        reference_targets = {node["id"]: (node, uri, start) for node, uri, start in functions}
        for node, uri, start in functions:
            params = port(uri, start)
            for item in self.server.request("textDocument/prepareCallHierarchy", params) or ():
                for call in self.server.request("callHierarchy/outgoingCalls", {"item": item}) or ():
                    if (callee := self.target(call["to"], allow_macro=True)) and callee["kind"] == "function":
                        if len(reference_targets) < MAX_FUNCTIONS and not callee.get("macroGenerated"):
                            target_uri, selection = item_location(call["to"])
                            reference_targets.setdefault(callee["id"], (callee, target_uri, selection["start"]))
                        for span in call.get("fromRanges", ()):
                            key = node["id"], callee["id"], span_key(span)
                            reference = edge(self.index, node, callee, span)
                            references[key] = reference
                            if is_invocation(self.index.sources[node["path"]], span):
                                calls[key] = reference
                for call in self.server.request("callHierarchy/incomingCalls", {"item": item}) or ():
                    if (caller := self.target(call["from"])) and caller["kind"] == "function":
                        for span in call.get("fromRanges", ()):
                            key = caller["id"], node["id"], span_key(span)
                            reference = edge(self.index, caller, node, span)
                            references[key] = reference
                            if is_invocation(self.index.sources[caller["path"]], span):
                                calls[key] = reference
        for node, uri, start in reference_targets.values():
            params = port(uri, start)
            params["context"] = {"includeDeclaration": False}
            for usage in self.server.request("textDocument/references", params) or ():
                usage_uri, span = item_location(usage)
                if span and self.add_neighbor(usage_uri):
                    caller = self.symbols.enclosing(usage_uri, span)
                    if caller:
                        references[caller["id"], node["id"], span_key(span)] = edge(self.index, caller, node, span)
        self.index.calls.extend(calls.values())
        self.index.references.extend(references.values())

    def imports(self, positions):
        known = set()
        for path, sites in positions.items():
            uri = (self.root / path).as_uri()
            for position in sites:
                definitions = self.server.request("textDocument/definition", port(uri, position)) or []
                if isinstance(definitions, dict):
                    definitions = [definitions]
                for location in definitions:
                    if (node := self.target(location)) and node["path"] != path:
                        source, target = f"f:{path}", f"f:{node['path']}"
                        key = source, target, position["line"]
                        if key not in known:
                            known.add(key)
                            self.index.imports.append({"source": source, "target": target, "analyzer": NAME,
                                                       "line": position["line"] + 1})


def span_key(span):
    return tuple((span[end]["line"], span[end]["character"]) for end in ("start", "end"))


def is_invocation(lines, span):
    end = span["end"]
    line = end["line"]
    if line >= len(lines):
        return False
    first_line = lines[line].encode("utf-16-le")[end["character"] * 2:].decode("utf-16-le", errors="ignore")
    following = (word for word, _, _ in tokens("\n".join([first_line, *lines[line + 1:line + 8]])))
    first = next(following, "")
    if first == "(":
        return True
    if first != "::" or next(following, "") != "<":
        return False
    depth = 1
    for word in following:
        if word == ";":
            return False
        depth += (word == "<") - (word == ">")
        if depth == 0:
            return next(following, "") == "("
    return False


def import_positions(text):
    files = list(tokens(text))
    words = [item[0] for item in files]
    line = 0
    offset = 0
    for index, word in enumerate(words):
        if word == "mod" and index + 2 < len(words) and words[index + 2] == ";":
            candidates = [index + 1]
        elif word == "use":
            candidates = []
            for part in range(index + 1, min(index + 90, len(words) - 1)):
                value, following = words[part], words[part + 1]
                if value == ";":
                    break
                if (value.isidentifier() or value.startswith("r#")) and following in {";", ",", "}", "as"}:
                    if words[part - 1] != "as":
                        candidates.append(part)
        else:
            continue
        for part in candidates:
            start = files[part][1]
            line += text.count("\n", offset, start)
            line_start = text.rfind("\n", 0, start) + 1
            yield {"line": line, "character": len(text[line_start:start].encode("utf-16-le")) // 2}
            offset = start


def python_bridges(index, symbols, documents):
    for path, text in documents.items():
        for owner, invocation, payload, program in scripts(path, text, symbols):
            node_id = f"rust-python:{path}:{payload['line']}:{payload['column']}"
            label = "内嵌 Python 脚本"
            file = index.nodes[f"f:{path}"]
            index.nodes.setdefault(node_id, {"id": node_id, "kind": "script", "language": "python", "name": label,
                                             "qualified": f"{path}:{payload['line']} · {label}", "path": path,
                                             "line": payload["line"], "end": payload["endLine"], "parent": file["id"],
                                             "group": file["group"], "doc": "Rust 子进程的 Python 源码参数"})
            index.calls.append({"source": owner["id"], "target": node_id, "analyzer": "python-subprocess",
                                "label": label, "bridge": {"node": node_id, "kind": "python-subprocess",
                                "export": f"{program} -c", **payload}, **invocation})


def scan(root, paths, warnings, *, layout=None, offsets=None):
    index = RustIndex(warnings=warnings)
    layout = layout or CargoLayout(root)
    documents = {}
    for path in paths:
        if (text := document(root, path, index)) is not None:
            documents[path] = text
        index.coverage[path] = {"state": "partial", "reason": "unreadable" if text is None else "incomplete"}
    if not documents:
        return index
    engine = executable()
    if engine is None:
        index.warnings.append("未找到 rust-analyzer，Rust 文件仍可浏览。可设置 CODEGRAPH_RUST_ANALYZER。")
        for path in documents:
            index.coverage[path]["reason"] = "analyzer-missing"
    else:
        analyze(root, engine, layout, documents, index, offsets or {})
    try:
        index.bindings = bindings(layout, index, documents)
    except (ValueError, RecursionError) as error:
        index.warnings.append(f"Rust 跨语言绑定索引不完整（{error}）")
    return index


def analyze(root, engine, layout, documents, index, offsets):
    cargo_program = shutil.which("cargo") if layout.options.trusted else None
    trusted = bool(cargo_program)
    if layout.options.trusted and not trusted:
        index.warnings.append("未找到 Cargo，已使用 Rust 轻量分析。")
    manifests = list(dict.fromkeys(str(layout.workspace(owner) / "Cargo.toml") for path in documents
                                   if (owner := layout.package(root / path)) is not None))
    trusted = trusted and bool(manifests)
    target = layout.options.target or ("cargo-default" if trusted else layout.target)
    index.profile = {"mode": "cargo" if trusted else "lightweight", "target": target,
                     "features": list(layout.options.features), "defaultFeatures": layout.options.default_features}
    cargo = {"buildScripts": {"enable": trusted}, "noDeps": not trusted}
    if trusted:
        command = [cargo_program, "check", "--offline", "--workspace", "--all-targets", "--message-format=json"]
        if layout.options.features:
            command.extend(["--features", ",".join(layout.options.features)])
        if not layout.options.default_features:
            command.append("--no-default-features")
        if layout.options.target:
            command.extend(["--target", layout.options.target])
        cargo["buildScripts"].update({"overrideCommand": command, "invocationStrategy": "per_workspace"})
        cargo.update({"features": list(layout.options.features), "extraArgs": ["--offline"],
                      "noDefaultFeatures": not layout.options.default_features,
                      **({"target": layout.options.target} if layout.options.target else {})})
    else:
        cargo["sysroot"] = None
    options = {"linkedProjects": manifests if trusted else [layout.project(documents)], "checkOnSave": False, "numThreads": 2,
               "cargo": cargo, "procMacro": {"enable": trusted}}
    try:
        with TemporaryDirectory(prefix="codegraph-rust-") as workspace:
            with LanguageServer([engine], Path(workspace), name=NAME, timeout=50 if trusted else 35,
                                status_method="experimental/serverStatus") as server:
                index.version = server.initialize(options)
                session = RustSession(server, root, index, documents.copy(), trusted=trusted)
                for path, text in documents.items():
                    session.open(path, text)
                ready = server.wait_ready(timeout=22 if trusted else 8)
                if not ready:
                    index.warnings.append("rust-analyzer 工作区加载未确认，结果可能不完整。")
                if trusted and server.status.get("health") in {"warning", "error"}:
                    index.profile["diagnostic"] = (server.status.get("message") or "Cargo 工作区状态异常").splitlines()[0][:500]
                    index.warnings.append("rust-analyzer 报告 Cargo 工作区不完整，请核对本地依赖缓存和工具链。")
                    ready = False
                for path in documents:
                    session.inspect(path)
                index.active = True
                python_bridges(index, session.symbols, documents)
                analyze_batch(session, documents, index, offsets, ready)
    except (OSError, LanguageServerError, RecursionError, ValueError) as error:
        index.warnings.append(f"Rust 分析不完整，已保留可浏览的源码和索引结果（{error}）")


def analyze_batch(session, documents, index, offsets, ready):
    by_file = defaultdict(list)
    for item in session.symbols.functions:
        by_file[item[0]["path"]].append(item)
    functions = []
    imports = {}
    import_count = 0
    progress = {}
    for path, text in documents.items():
        prior = offsets.get(path, {})
        items = by_file[path]
        positions = list(import_positions(text))
        function_start = min(prior.get("functionsDone", 0), len(items))
        import_start = min(prior.get("importsDone", 0), len(positions))
        selected = items[function_start:function_start + MAX_FUNCTIONS - len(functions)]
        sites = positions[import_start:import_start + MAX_IMPORTS - import_count]
        functions.extend(selected)
        imports[path] = sites
        import_count += len(sites)
        progress[path] = {"functionsDone": function_start + len(selected), "functionsTotal": len(items),
                          "importsDone": import_start + len(sites), "importsTotal": len(positions)}
    session.relations(functions)
    session.imports(imports)
    for path, info in progress.items():
        remaining = info["functionsDone"] < info["functionsTotal"] or info["importsDone"] < info["importsTotal"]
        reason = "incomplete" if not ready else "budget" if remaining else "neighbor-limit" if session.neighbor_limit else ""
        index.coverage[path] = {**info, "state": "partial" if reason else "indexed", "reason": reason}
    for path in session.neighbors:
        index.coverage[path] = {"state": "partial", "reason": "neighbor"}
