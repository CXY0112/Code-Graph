"""Small, synchronous JSON-RPC client for one local clangd indexing session."""

import json
from queue import Empty, Queue
import subprocess
from threading import Thread
from time import monotonic


class ClangdError(RuntimeError):
    pass


class Clangd:
    def __init__(self, executable, root, database):
        flags = ["--background-index=false", "--enable-config=false", "--log=error", "-j=2"]
        if database:
            flags.append(f"--compile-commands-dir={database}")
        self.process = subprocess.Popen([executable, *flags], cwd=root, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.responses = Queue()
        self.reader = Thread(target=self.read, daemon=True)
        self.reader.start()
        self.next_id = 0
        self.deadline = monotonic() + 35
        self.root = root

    def initialize(self):
        result = self.request("initialize", {
            "processId": None, "rootUri": self.root.as_uri(),
            "capabilities": {"general": {"positionEncodings": ["utf-16"]}, "textDocument": {
                "documentSymbol": {"hierarchicalDocumentSymbolSupport": True}, "callHierarchy": {}}},
        })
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
                body = stream.read(int(headers[b"content-length"]))
                packet = json.loads(body)
                if "id" in packet:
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

    def request(self, method, params):
        self.next_id += 1
        identifier = self.next_id
        self.send({"id": identifier, "method": method, "params": params})
        try:
            while monotonic() < self.deadline:
                packet = self.responses.get(timeout=max(0, self.deadline - monotonic()))
                if packet is None:
                    raise ClangdError("clangd 提前退出")
                if "method" in packet:  # No client-side actions are needed for indexing.
                    self.send({"id": packet["id"], "error": {"code": -32601, "message": "Unsupported request"}})
                elif packet["id"] == identifier:
                    if "error" in packet:
                        if packet["error"].get("code") in {-32601, -32801, -32001} and method != "initialize":
                            return None
                        raise ClangdError(f"clangd 请求失败（{method}）")
                    return packet.get("result")
        except Empty:
            pass
        raise ClangdError("clangd 索引超时")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        try:
            self.deadline = monotonic() + 1
            self.request("shutdown", None)
            self.notify("exit", None)
            self.process.wait(timeout=1)
        except (ClangdError, OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=1)
        self.process.stdin.close()
        self.process.stdout.close()
