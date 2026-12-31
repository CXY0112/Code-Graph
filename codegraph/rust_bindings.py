"""Read explicit PyO3 and napi-rs exports from project source without loading extensions."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from .rust_python import string, subexpressions, tokens


@dataclass
class Item:
    kind: str
    name: str
    namespace: tuple
    attributes: dict
    start: int
    body: int
    end: int
    owner: str = ""


class RustSource:
    def __init__(self, path, text, module):
        self.path = path
        self.text = text
        self.lexical = list(tokens(text))
        self.words = [word for word, _, _ in self.lexical]
        self.offsets = [0, *(m.end() for m in re.finditer("\n", text))]
        self.items = list(self.declarations(0, len(self.words), module))

    def position(self, offset):
        line = bisect_right(self.offsets, offset) - 1
        prefix = self.text[self.offsets[line]:offset]
        return line + 1, len(prefix.encode("utf-8")), len(prefix.encode("utf-16-le")) // 2

    def span(self, start, end=None):
        line, column, _ = self.position(self.lexical[start][1])
        end_line, end_column, _ = self.position(self.lexical[end if end is not None else start][2])
        return {"line": line, "column": column, "endLine": end_line, "endColumn": end_column}

    def declarations(self, start, end, namespace, owner=""):
        words = self.words
        attrs = {}
        i = start
        while i < end:
            word = words[i]
            if words[i:i + 2] == ["#", "["]:
                _, cursor = subexpressions(words, i + 1)
                name = i + 2
                while words[name + 1:name + 2] == ["::"]:
                    name += 2
                if name < cursor - 1:
                    attrs[words[name]] = (i, words[name + 1:cursor - 1])
                i = cursor
                continue
            if word in {"pub", "async", "unsafe", "extern", "default", "const"}:
                i += 1
                if word == "pub" and words[i:i + 1] == ["("]:
                    _, i = subexpressions(words, i)
                elif word == "extern" and i < end and string(words[i]) is not None:
                    i += 1
                continue
            if word in {"mod", "fn", "struct", "impl", "use", "enum"} and i + 1 < end:
                name = words[i + 1].removeprefix("r#")
                body = i + 2
                while body < end and words[body] != ";" and (word == "use" or words[body] != "{"):
                    if words[body] in {"(", "[", "{"}:
                        _, body = subexpressions(words, body)
                    else:
                        body += 1
                cursor = body + 1
                if body < end and words[body] == "{":
                    _, cursor = subexpressions(words, body)
                if cursor <= end + 1 and (word == "impl" or name.isidentifier()):
                    item = Item(word, name, namespace, attrs, i + 1, body, min(cursor, end), owner)
                    yield item
                    if word in {"mod", "impl"} and body < end and words[body] == "{":
                        if word == "mod":
                            yield from self.declarations(body + 1, cursor - 1, (*namespace, name))
                        elif i + 2 == body and "napi" in attrs:
                            yield from self.declarations(body + 1, cursor - 1, namespace, name)
                i = cursor
            elif word in {"{", "(", "["}:
                _, i = subexpressions(words, i)
            else:
                i += 1
            attrs = {}

    def node(self, item, index):
        line, _, column = self.position(self.lexical[item.start][1])
        node_id = f"rust:{self.path}:{line}:{column}"
        if node_id not in index.nodes:
            parent = index.nodes[f"f:{self.path}"]
            end = self.span(max(item.start, item.end - 1))["endLine"]
            index.nodes[node_id] = {"id": node_id, "kind": "function" if item.kind == "fn" else "type",
                                    "language": "rust", "name": item.name, "path": self.path, "line": line,
                                    "end": end, "qualified": "::".join(filter(None, (*item.namespace, item.owner, item.name))),
                                    "parent": parent["id"], "group": parent["group"], "doc": ""}
        return node_id


def option(item, key):
    for attr in ("pyo3", "pyfunction", "pymodule", "napi"):
        if attr not in item.attributes:
            continue
        _, words = item.attributes[attr]
        for i in range(len(words) - 2):
            if words[i:i + 2] == [key, "="]:
                return string(words[i + 2])


def module_path(path, root):
    if path == root:
        return ()
    relative = path.relative_to(root.parent) if path.is_relative_to(root.parent) else PurePosixPath(path.name)
    return (*relative.parts[:-1], *((relative.stem,) if relative.stem != "mod" else ()))


def local_paths(parts, namespace):
    if parts[0] == "crate":
        return [parts[1:]]
    if parts[0] == "self":
        return [(*namespace, *parts[1:])]
    if parts[0] == "super":
        return [(*namespace[:-1], *parts[1:])]
    return list(dict.fromkeys([(*namespace, *parts), parts]))


def python_exports(sources, config):
    functions = defaultdict(list)
    for source in sources:
        for item in source.items:
            if item.kind == "fn" and "pyfunction" in item.attributes and not item.owner:
                functions[(*item.namespace, item.name)].append((source, item))
    for source in sources:
        words = source.words
        for item in source.items:
            if item.kind not in {"fn", "mod"} or "pymodule" not in item.attributes:
                continue
            name = option(item, "name") or item.name
            module = config if config and config.rsplit(".", 1)[-1] == name else name
            if item.kind == "fn":
                for idx in range(item.body + 1, item.end - 5):
                    if (words[idx] != "." or words[idx + 1] not in {"add_function", "add_wrapped"}
                            or words[idx + 2:idx + 6] != ["(", "wrap_pyfunction", "!", "("]):
                        continue
                    arguments, _ = subexpressions(words, idx + 5)
                    if not arguments:
                        continue
                    start, stop = arguments[0]
                    yield from find_python_export(functions, module, item.namespace, source, idx + 3, start, stop)
            else:
                namespace = (*item.namespace, item.name)
                for nested in source.items:
                    if nested.namespace != namespace:
                        continue
                    if "pyfunction" in nested.attributes and nested.kind == "fn":
                        export = option(nested, "name") or nested.name
                        yield f"{module}.{export}", source, nested, source.span(nested.attributes["pyfunction"][0], nested.start)
                    elif "pymodule_export" in nested.attributes and nested.kind == "use":
                        for parts, start, stop in use_paths(words, nested.start, nested.body):
                            yield from find_python_export(functions, module, namespace, source,
                                                          nested.attributes["pymodule_export"][0], start, stop, parts)


def use_paths(words, start, stop, prefix=()):
    parts = list(prefix)
    for index in range(start, stop, 2):
        if words[index] == "{":
            items, end = subexpressions(words, index)
            if end == stop:
                for child_start, child_stop in items:
                    yield from use_paths(words, child_start, child_stop, tuple(parts))
            return
        name = words[index].removeprefix("r#")
        if not name.isidentifier() or index + 1 < stop and words[index + 1] != "::":
            return
        parts.append(name)
    if parts and (stop - start) % 2 == 1:
        yield tuple(parts), start, stop


def find_python_export(functions, module, namespace, source, registration, start, stop, parts=None):
    if parts is None:
        matches = list(use_paths(source.words, start, stop))
        if len(matches) != 1:
            return
        parts, _, _ = matches[0]
    matches = [entry for name in local_paths(parts, namespace) for entry in functions.get(name, ())]
    if len(matches) == 1:
        definition, item = matches[0]
        export = option(item, "name") or item.name
        yield f"{module}.{export}", definition, item, {"path": source.path, **source.span(registration, stop - 1)}


def camel_case(name):
    head, *tail = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in tail)


def node_exports(sources):
    classes = {(item.namespace, item.name): option(item, "js_name") or item.name
               for source in sources for item in source.items
               if item.kind == "struct" and "napi" in item.attributes}
    for source in sources:
        for item in source.items:
            if item.kind != "fn" or "napi" not in item.attributes:
                continue
            export = option(item, "js_name") or camel_case(item.name)
            if item.owner:
                cls = classes.get((item.namespace, item.owner))
                if not cls:
                    continue
                flags = item.attributes["napi"][1]
                if any(flag in flags for flag in ("getter", "setter")):
                    continue
                export = cls if "constructor" in flags else f"{cls}.{export}"
            yield export, source, item, source.span(item.attributes["napi"][0], item.start)


def bindings(layout, index, documents):
    packages = defaultdict(list)
    for path, text in documents.items():
        owner = layout.package(layout.root / path)
        if owner is not None:
            packages[owner].append((path, text))
    records = {"pyo3": defaultdict(list), "node-api": defaultdict(list)}
    for owner, paths in packages.items():
        meta = layout.native_package(owner)
        if not meta:
            continue
        root = PurePosixPath(meta["root"])
        sources = [RustSource(path, text, module_path(PurePosixPath(path), root)) for path, text in paths]
        exports = []
        if meta["python"]:
            exports.extend(("pyo3", name, name, source, item, evidence)
                           for name, source, item, evidence in python_exports(sources, meta["pythonName"]))
        if meta["node"]:
            exports.extend(("node-api", f"{module}.{name}", f"{module}.{name}", source, item, evidence)
                           for name, source, item, evidence in node_exports(sources) for module in meta["nodeNames"])
        for kind, name, exported, source, item, evidence in exports:
            records[kind][name].append({"target": source.node(item, index), "node": f"f:{evidence.get('path', source.path)}",
                                        "kind": kind, "export": exported,
                                        **{key: value for key, value in evidence.items() if key != "path"}})
    return {kind: {name: items[0] for name, items in collection.items() if len(items) == 1}
            for kind, collection in records.items()}
