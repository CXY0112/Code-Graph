"""Bounded stdio transport and source positions shared by local language servers."""

import json
from collections import defaultdict
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import url2pathname


class LanguageServerError(RuntimeError):
    pass


class LanguageServer:
    def __init__(self, command, root, *, name, timeout=35, status_method=None):
        self.process = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.responses = Queue()
        self.name = name
        self.status_method = status_method
        self.status = {}
        self.next_id = 0
        self.deadline = monotonic() + timeout
        self.root = root
        self.reader = Thread(target=self.read, daemon=True)
        self.reader.start()

    def initialize(self, options=None):
        capabilities = {"general": {"positionEncodings": ["utf-16"]}, "textDocument": {
            "documentSymbol": {"hierarchicalDocumentSymbolSupport": True}, "callHierarchy": {}}}
        if self.status_method:
            capabilities["experimental"] = {"serverStatusNotification": True}
        params = {"processId": None, "rootUri": self.root.as_uri(), "capabilities": capabilities}
        if options is not None:
            params["initializationOptions"] = options
        result = self.request("initialize", params)
        self.notify("initialized", {})
        return result.get("serverInfo", {}).get("version")

    def read(self):
        try:
            stream = self.process.stdout
            while header := stream.readline():
                headers = {}
                while header.strip():
                    key, value = header.split(b":", 1)
                    headers[key.lower()] = value.strip()
                    header = stream.readline()
                packet = json.loads(stream.read(int(headers[b"content-length"])))
                if "id" in packet or self.status_method and packet.get("method") == self.status_method:
                    self.responses.put(packet)
        except (OSError, ValueError, KeyError):
            pass
        finally:
            self.responses.put(None)

    def send(self, message):
        body = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode("utf-8")
        stream = self.process.stdin
        stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
        stream.flush()

    def notify(self, method, params):
        self.send({"method": method, "params": params})

    def next_response(self, deadline):
        while monotonic() < deadline:
            packet = self.responses.get(timeout=max(0, deadline - monotonic()))
            if packet is None:
                raise LanguageServerError(f"{self.name} 提前退出")
            method = packet.get("method")
            if not method:
                return packet
            if "id" not in packet:
                if method == self.status_method:
                    self.status = packet.get("params", {})
                return {}
            if method == "window/workDoneProgress/create":
                self.send({"id": packet["id"], "result": None})
            else:
                self.send({"id": packet["id"], "error": {"code": -32601, "message": "Unsupported request"}})
        raise Empty

    def wait_ready(self, timeout=8):
        deadline = min(self.deadline, monotonic() + timeout)
        try:
            while not self.status.get("quiescent"):
                self.next_response(deadline)
        except Empty:
            return False
        return self.status.get("health") != "error"

    def request(self, method, params):
        self.next_id += 1
        identifier = self.next_id
        self.send({"id": identifier, "method": method, "params": params})
        try:
            while True:
                packet = self.next_response(self.deadline)
                if packet.get("id") != identifier:
                    continue
                if "error" in packet:
                    if packet["error"].get("code") in {-32601, -32801, -32001} and method != "initialize":
                        return None
                    raise LanguageServerError(f"{self.name} 请求失败（{method}）")
                return packet.get("result")
        except Empty:
            raise LanguageServerError(f"{self.name} 索引超时") from None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        try:
            self.deadline = monotonic() + 1
            self.request("shutdown", None)
            self.notify("exit", None)
            self.process.wait(timeout=1)
        except (LanguageServerError, OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=1)
        self.process.stdin.close()
        self.process.stdout.close()


def point(position):
    return position["line"], position["character"]


def utf8_column(lines, position):
    line, column = point(position)
    text = lines[line] if 0 <= line < len(lines) else ""
    return len(text.encode("utf-16-le")[:column * 2].decode("utf-16-le", errors="ignore").encode("utf-8"))


def source_range(lines, span):
    start, end = span["start"], span["end"]
    return {"line": start["line"] + 1, "column": utf8_column(lines, start),
            "endLine": end["line"] + 1, "endColumn": utf8_column(lines, end)}


class Symbols:
    def __init__(self, root, index, language, kinds):
        self.root = root
        self.index = index
        self.language = language
        self.kinds = kinds
        self.locations = {}
        self.spans = defaultdict(list)
        self.functions = []

    def path(self, uri):
        url = urlsplit(uri)
        if url.scheme != "file" or url.netloc not in {"", "localhost"}:
            return None
        try:
            return Path(url2pathname(url.path)).resolve().relative_to(self.root).as_posix()
        except (OSError, RuntimeError, ValueError):
            return None

    def add(self, file, uri, symbol, parent, prefix=""):
        if "selectionRange" not in symbol:
            return
        path = file["path"]
        start = symbol["selectionRange"]["start"]
        line, column = point(start)
        name = symbol["name"]
        qualified = prefix + name
        kind = self.kinds.get(symbol["kind"])
        if kind:
            node_id = f"{self.language}:{path}:{line + 1}:{column}"
            span = symbol["range"]
            node = {"id": node_id, "kind": kind, "language": self.language, "name": name,
                    "qualified": qualified, "path": path, "line": line + 1,
                    "end": span["end"]["line"] + 1, "parent": parent, "group": file["group"],
                    "signature": symbol.get("detail", ""), "doc": ""}
            self.index.nodes[node_id] = node
            self.locations[path, line, column] = node
            self.spans[path].append((point(span["start"]), point(span["end"]), node))
            if kind == "function":
                self.functions.append((node, uri, start))
            parent = node_id
        prefix = qualified + "::" if kind or symbol["kind"] in {2, 3} else prefix
        for child in symbol.get("children", ()):
            self.add(file, uri, child, parent, prefix)

    def sort_spans(self, path):
        self.spans[path].sort(key=lambda entry: (-entry[0][0], -entry[0][1], entry[1]))

    def defined_at(self, uri, span):
        return self.locations.get((self.path(uri), *point(span["start"])))

    def enclosing(self, uri, span):
        path = self.path(uri)
        position = point(span["start"])
        for start, end, node in self.spans.get(path, ()):
            if start <= position < end and node["kind"] == "function":
                return node
        return self.index.nodes.get(f"f:{path}")
