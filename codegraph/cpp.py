"""Index C++ symbols and calls with clangd and resolve explicit pybind11 exports."""

from collections import defaultdict
from dataclasses import dataclass, field
import os
import re
import shutil

from .clangd import Clangd, ClangdError
from .lsp import Symbols, point, source_range, utf8_column


EXTENSIONS = frozenset({".cpp", ".cc", ".cxx", ".c++", ".h", ".hpp", ".hh", ".hxx"})
MAX_FILES = 80
MAX_FUNCTIONS = 300
KINDS = {5: "class", 6: "function", 9: "function", 12: "function", 23: "class"}
TOKEN = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[A-Za-z_]\w*|::|[^\s]')
MODULE = re.compile(r"\bPYBIND11_MODULE\s+\(\s+(\w+)\s+,\s+(\w+)\s+\)\s+\{")


@dataclass
class CppIndex:
    nodes: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    includes: list = field(default_factory=list)
    references: list = field(default_factory=list)
    bindings: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    version: str | None = None
    active: bool = False


def followed_by_call(lines, position):
    line, column = point(position)
    if line >= len(lines):
        return False
    tail = lines[line].encode("utf-16-le")[column * 2:].decode("utf-16-le", errors="ignore")
    text = "\n".join([tail, *lines[line + 1:line + 8]])
    tokens = (match[0] for match in TOKEN.finditer(text) if not match[0].startswith(("//", "/*")))
    first = next(tokens, "")
    if first != "<":
        return first == "("
    depth = 1
    for token in tokens:
        if token in {";", "{"}:
            return False
        depth += (token == "<") - (token == ">")
        if depth == 0:
            return next(tokens, "") == "("
    return False


def edge(index, caller, target, span):
    lines = index.sources[caller["path"]]
    return {"source": caller["id"], "target": target["id"], "label": target["name"], "analyzer": "clangd",
            **source_range(lines, span)}


def exports(text):
    """Yield explicit free-function declarations from PYBIND11_MODULE blocks."""
    tokens = [match for match in TOKEN.finditer(text) if not match[0].startswith(("//", "/*"))]
    tokens_text = " ".join(match[0] for match in tokens)
    starts = {}
    offset = 0
    for i, token in enumerate(tokens):
        starts[offset] = i
        offset += len(token[0]) + 1
    for module in MODULE.finditer(tokens_text):
        module_name, variable = module.groups()
        brace = starts.get(module.end() - 1)
        if brace is None:
            continue
        start = brace + 1
        depth = 1
        for end in range(start, len(tokens)):
            depth += (tokens[end][0] == "{") - (tokens[end][0] == "}")
            if not depth:
                break
        if depth:
            continue
        for i in range(start, end - 6):
            window = [token[0] for token in tokens[i:i + 7]]
            if window[:4] != [variable, ".", "def", "("] or window[5:7] != [",", "&"]:
                continue
            name = window[4].strip('"')
            if not (window[4].startswith('"') and name.isidentifier()):
                continue
            target = i + 7
            if tokens[target][0] == "::":
                target += 1
            while target + 2 < end and tokens[target + 1][0] == "::":
                target += 2
            if target + 1 < end and tokens[target][0].isidentifier() and tokens[target + 1][0] in {",", ")"}:
                yield module_name, name, tokens[target].start()


def scan_relations(server, root, index, symbols, documents):
    seen_calls, seen_refs = set(), set()
    for node, uri, start in symbols.functions[:MAX_FUNCTIONS]:
        params = {"textDocument": {"uri": uri}, "position": start}
        for item in server.request("textDocument/prepareCallHierarchy", params) or ():
            for call in server.request("callHierarchy/outgoingCalls", {"item": item}) or ():
                location = call["to"]
                callee = symbols.defined_at(location["uri"], location["selectionRange"])
                if callee is None:
                    continue
                for span in call["fromRanges"]:
                    if not followed_by_call(index.sources[node["path"]], span["end"]):
                        continue  # clangd call hierarchy also reports references like &function.
                    relation = edge(index, node, callee, span)
                    key = node["id"], callee["qualified"], callee["signature"], *point(span["start"])
                    if key not in seen_calls:
                        seen_calls.add(key)
                        index.calls.append(relation)
    for node, uri, start in symbols.functions[:MAX_FUNCTIONS]:
        params = {"textDocument": {"uri": uri}, "position": start, "context": {"includeDeclaration": False}}
        for location in server.request("textDocument/references", params) or ():
            span = location["range"]
            caller = symbols.enclosing(location["uri"], span)
            if caller:
                declaration = symbols.defined_at(location["uri"], span)
                if declaration and declaration["qualified"] == node["qualified"]:
                    continue
                key = caller["id"], node["qualified"], node["signature"], *point(span["start"])
                if key not in seen_calls and key not in seen_refs:
                    seen_refs.add(key)
                    index.references.append(edge(index, caller, node, span))

    found = defaultdict(list)
    for path, text in documents.items():
        uri = (root / path).as_uri()
        file = index.nodes[f"f:{path}"]
        document = {"uri": uri}
        for link in server.request("textDocument/documentLink", {"textDocument": document}) or ():
            target = symbols.path(link["target"]) if link.get("target") else None
            included = index.nodes.get(f"f:{target}")
            if included:
                index.includes.append(edge(index, file, included, link["range"]))
        for module, name, offset in exports(text):
            line = text.count("\n", 0, offset)
            column = len(text[text.rfind("\n", 0, offset) + 1:offset].encode("utf-16-le")) // 2
            params = {"textDocument": document, "position": {"line": line, "character": column}}
            locations = server.request("textDocument/definition", params) or []
            if isinstance(locations, dict):
                locations = [locations]
            targets = {node["id"] for loc in locations
                       if (node := symbols.defined_at(loc.get("targetUri") or loc["uri"],
                                                     loc.get("targetSelectionRange") or loc["range"]))
                       and node["kind"] == "function"}
            if len(targets) == 1:
                found[f"{module}.{name}"].append({"target": targets.pop(), "node": file["id"], "line": line + 1,
                                                  "column": utf8_column(index.sources[path], params["position"]),
                                                  "kind": "pybind11", "export": f"{module}.{name}"})
    index.bindings = {name: bindings[0] for name, bindings in found.items() if len(bindings) == 1}


def scan(root, paths, warnings):
    index = CppIndex(warnings=warnings)
    documents = {}
    for path in paths:
        file_id = f"f:{path}"
        try:
            text = (root / path).read_text(encoding="utf-8-sig")
            documents[path] = text
            error = ""
        except (OSError, UnicodeError):
            text = ""
            error = "C++ 源码无法按 UTF-8 读取"
        index.sources[path] = text.splitlines()
        parts = path.split("/")
        index.nodes[file_id] = {"id": file_id, "kind": "file", "language": "cpp", "name": parts[-1],
                                "qualified": path, "path": path, "line": 1, "end": len(index.sources[path]),
                                "parent": None, "group": f"g:{parts[0]}", "doc": "", "error": error}
    if not documents:
        return index
    executable = shutil.which(os.environ.get("CODEGRAPH_CLANGD") or "clangd")
    if executable is None:
        index.warnings.append("未找到 clangd，C++ 文件可浏览，符号和调用分析待配置。")
        return index
    database = next((directory for directory in (root, root / "build")
                     if (directory / "compile_commands.json").is_file()), None)
    if database is None:
        index.warnings.append("未找到 compile_commands.json，clangd 使用默认编译参数，C++ 解析可能不完整。")
    symbols = Symbols(root, index, "cpp", KINDS)
    try:
        with Clangd(executable, root, database) as server:
            index.version = server.initialize()
            index.active = True
            for path, text in documents.items():
                server.notify("textDocument/didOpen", {"textDocument": {"uri": (root / path).as_uri(),
                              "languageId": "cpp", "version": 1, "text": text}})
            for path in documents:
                uri = (root / path).as_uri()
                file = index.nodes[f"f:{path}"]
                for symbol in server.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}) or ():
                    symbols.add(file, uri, symbol, file["id"])
            for path in symbols.spans:
                symbols.sort_spans(path)
            if len(symbols.functions) > MAX_FUNCTIONS:
                index.warnings.append(f"已达到 {MAX_FUNCTIONS} 个 C++ 函数的调用和引用扫描上限。")
            scan_relations(server, root, index, symbols, documents)
    except (ClangdError, OSError) as error:
        index.warnings.append(f"C++ 分析不完整，保留已索引结果（{error}）")
    return index
