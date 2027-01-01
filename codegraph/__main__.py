"""Run the Code Graph workbench on the local machine."""

import argparse
import json
import socket
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .agent_api import PREFIX, AgentQuery, QueryError
from .agent_view import AgentViews, evidence_presentation
from .analysis import Analyzer
from .precision import Precision
from .scoped_workspace import ScopedWorkspace
from .rust_project import RustOptions
from .workspace import index_workspace


HERE = Path(__file__).resolve().parent
DEMO = HERE.parent / "examples" / "parcel_flow"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/graph.js": ("graph.js", "text/javascript; charset=utf-8"),
    "/views.js": ("views.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/icons.svg": ("icons.svg", "image/svg+xml"),
    "/pixelify-sans.woff2": ("pixelify-sans.woff2", "font/woff2"),
}


class Workbench(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, port, root, analyzer: Analyzer = index_workspace, *, scope_factory=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.address = f"127.0.0.1:{self.server_port}"
        self.analyzer = analyzer
        self.scope_factory = scope_factory
        self.workspace, self.project = self.open_project(root)
        self.lock = threading.Lock()
        self.directory_dialog = threading.Lock()
        self.precision = Precision()
        self.agent_views = AgentViews()

    def open_project(self, root):
        if self.scope_factory is None:
            return None, self.analyzer(root)
        workspace = self.scope_factory(root)
        return workspace, workspace.catalog

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, content, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(content)

    def json(self, status, value):
        self.respond(status, json.dumps(value, ensure_ascii=False).encode(),
                     "application/json; charset=utf-8")

    def valid_host(self):
        if self.headers.get("Host") == self.server.address:
            return True
        self.json(403, {"error": "请通过启动时显示的本地地址打开 Code Graph"})
        return False

    def do_GET(self):
        if not self.valid_host():
            return
        url = urlsplit(self.path)
        if url.path in ASSETS:
            asset, content_type = ASSETS[url.path]
            self.respond(200, (HERE / "web" / asset).read_bytes(), content_type)
        elif url.path == "/api/project":
            self.json(200, self.server.project.graph)
        elif url.path == PREFIX + "precision":
            params = {key: values[0] for key, values in parse_qs(url.query).items()}
            self.refine(params, start=False)
        elif url.path == PREFIX + "ui/evidence":
            try:
                result = evidence_presentation(self.server.project, f"http://{self.server.address}", parse_qs(url.query))
            except QueryError as error:
                self.json(error.status, {"error": str(error)})
            else:
                self.json(200, result)
        elif url.path == PREFIX + "ui/selection":
            params = parse_qs(url.query)
            try:
                with self.server.lock:
                    result = self.server.agent_views.read_selection(
                        self.server.project, f"http://{self.server.address}",
                        params.get("project", [""])[0], params.get("view", [None])[0],
                    )
            except QueryError as error:
                self.json(error.status, {"error": str(error)})
            else:
                self.json(200, result)
        elif url.path.startswith(PREFIX):
            query = AgentQuery(self.server.project, f"http://{self.server.address}", parse_qs(url.query))
            try:
                result = query.respond(url.path[len(PREFIX):])
            except QueryError as error:
                self.json(error.status, {"error": str(error)})
            else:
                self.json(200, result)
        elif url.path in {"/api/source", "/api/dispatch", "/api/candidates"}:
            params = parse_qs(url.query)
            project = self.server.project
            node_id = params.get("id", [""])[0]
            revision = params.get("revision", [project.identity["revision"]])[0]
            if params.get("project", [""])[0] != project.graph["path"] or revision != project.identity["revision"]:
                self.json(409, {"error": "项目或图谱已更新，请重新加载蓝图"})
                return
            if url.path == "/api/candidates":
                self.json(200, {"calls": project.candidates()})
                return
            if url.path == "/api/dispatch":
                candidates = project.dispatch(node_id)
                if candidates is None:
                    self.json(404, {"error": "找不到要追踪的函数"})
                else:
                    self.json(200, {"calls": candidates})
                return
            try:
                start = int(params["start"][0]) if "start" in params else None
            except ValueError:
                self.json(400, {"error": "源码行号无效"})
                return
            preview = project.preview(node_id, start)
            if preview is None:
                self.json(404, {"error": "找不到源码位置"})
                return
            self.json(200, preview)
        else:
            self.json(404, {"error": "页面不存在"})

    def do_POST(self):
        if not self.valid_host():
            return
        if self.path not in {"/api/project", "/api/pick-directory", PREFIX + "precision", PREFIX + "analyze",
                             PREFIX + "ui/session", PREFIX + "ui/present"}:
            self.json(404, {"error": "页面不存在"})
            return
        if self.headers.get("Origin") != f"http://{self.server.address}":
            self.json(403, {"error": "请求来自非本地工作台页面"})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 16000 or self.headers.get_content_type() != "application/json":
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict) or not isinstance(data.get("path", ""), str):
                raise ValueError
        except (ValueError, UnicodeError):
            self.json(400, {"error": "请求内容无效"})
            return
        if self.path == PREFIX + "precision":
            self.refine(data, start=True)
            return
        if self.path == PREFIX + "analyze":
            self.analyze_scope(data)
            return
        if self.path in {PREFIX + "ui/session", PREFIX + "ui/present"}:
            try:
                with self.server.lock:
                    result = self.server.agent_views.respond(
                        self.server.project, f"http://{self.server.address}", data,
                        present=self.path == PREFIX + "ui/present",
                    )
            except QueryError as error:
                self.json(error.status, {"error": str(error)})
            else:
                self.json(200, result)
            return
        if self.path == "/api/pick-directory":
            self.pick_directory(data.get("path", ""))
            return
        try:
            with self.server.lock:
                current = self.server.project.graph["path"]
                root = DEMO if data.get("demo") is True else Path(data.get("path") or current).expanduser()
                self.server.workspace, self.server.project = self.server.open_project(root)
                self.server.agent_views.clear()
                project = self.server.project
        except (OSError, RuntimeError, ValueError):
            self.json(400, {"error": "目录不存在或无法读取，请检查项目路径"})
            return
        self.json(200, project.graph)

    def analyze_scope(self, params):
        node_id, depth = params.get("id"), params.get("depth", 2)
        advance = params.get("nextBatch", False)
        if not isinstance(node_id, str) or type(depth) is not int or not 1 <= depth <= 5 or type(advance) is not bool:
            self.json(400, {"error": "请指定要分析的节点，深度应为 1 到 5"})
            return
        with self.server.lock:
            workspace, index = self.server.workspace, self.server.project
        if workspace is None:
            self.json(400, {"error": "当前工作台已使用全量分析"})
            return
        if params.get("project") != index.identity["id"] or params.get("generation") != workspace.generation:
            self.json(409, {"error": "项目目录已更新，请重新打开当前视图"})
            return
        node = index.nodes.get(node_id)
        if node is None or node_id == "d:":
            self.json(404, {"error": "请选择要分析的文件、子目录或代码节点"})
            return
        anchor = node_id if node["kind"] == "folder" else node["file"]
        try:
            with workspace.lock:
                with self.server.lock:
                    current = self.server.project
                    if (self.server.workspace is not workspace or advance and
                            (params.get("revision") != current.identity["revision"]
                             or current.graph["scope"]["anchor"] != anchor or current.graph["scope"]["depth"] != depth)):
                        self.json(409, {"error": "分析范围已更新，请重新打开当前视图"})
                        return
                project = workspace.analyze(anchor, depth, next_batch=advance)
                with self.server.lock:
                    if self.server.workspace is not workspace:
                        self.json(409, {"error": "项目目录已更新，请重新打开当前视图"})
                        return
                    self.server.project = project
        except (OSError, RuntimeError, ValueError):
            self.json(400, {"error": "当前范围无法分析，请检查文件是否已移动或不可读"})
            return
        if params.get("summary") is True:
            query = AgentQuery(project, f"http://{self.server.address}", {})
            self.json(200, query.respond("project"))
        else:
            self.json(200, project.graph)

    def refine(self, params, *, start):
        index = self.server.project
        if params.get("project") != index.identity["id"] or params.get("revision") != index.identity["revision"]:
            self.json(409, {"error": "项目或图谱已更新，请重新查询"})
            return
        node_id = params.get("id")
        node = index.nodes.get(node_id) if isinstance(node_id, str) else None
        if node is None:
            self.json(404, {"error": "找不到指定节点"})
            return
        if node["kind"] not in {"file", "function", "data"}:
            self.json(400, {"error": "精查支持函数、数据和文件"})
            return
        report = self.server.precision.request(index, node, start=start)
        self.json(200, {"apiVersion": 1, "project": index.identity, **report})

    def pick_directory(self, path):
        if not self.server.directory_dialog.acquire(blocking=False):
            self.json(409, {"error": "目录选择窗口已打开，请在系统窗口中完成选择"})
            return
        try:
            start = Path(path).expanduser()
            if not path or not start.is_dir():
                start = Path(self.server.project.graph["path"])
            result = subprocess.run(
                [sys.executable, "-B", str(HERE / "picker.py"), str(start.absolute())],
                stdin=subprocess.DEVNULL, capture_output=True, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            selected = json.loads(result.stdout)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            self.json(503, {"error": "无法打开系统目录选择窗口，请手动输入目录路径"})
        else:
            self.json(200, {"path": selected})
        finally:
            self.server.directory_dialog.release()

    def log_message(self, *_args):
        pass


def create_workbench(port, project, frontend_scope=None, rust_options=None):
    def scope_factory(path):
        is_initial = path.resolve() == project
        return ScopedWorkspace(path, frontend_scope=frontend_scope if is_initial else None,
                               rust_options=rust_options if is_initial and rust_options is not None else RustOptions())

    return Workbench(port, project, scope_factory=scope_factory)


def main():
    parser = argparse.ArgumentParser(description="在浏览器里浏览 Python、C++、JS、TS 和 Rust 项目的结构与调用关系")
    parser.add_argument("project", nargs="?", type=Path, default=DEMO)
    parser.add_argument("--frontend-scope", type=Path, help="在项目内限定 JS/TS 扫描目录")
    parser.add_argument("--rust-feature", action="append", default=[], help="启用 Rust feature，可重复指定 crate/feature")
    parser.add_argument("--rust-no-default-features", action="store_true", help="关闭 Rust 工作区的默认 feature")
    parser.add_argument("--rust-target", help="按指定 Rust 目标三元组分析")
    parser.add_argument("--rust-trusted", action="store_true", help="仅对启动时指定的项目使用本地 Cargo 缓存，允许运行构建脚本和过程宏")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        project = args.project.expanduser().resolve(strict=True)
        rust_options = RustOptions(tuple(args.rust_feature), args.rust_target, args.rust_trusted, not args.rust_no_default_features)

        server = create_workbench(args.port, project, args.frontend_scope, rust_options)
    except (OSError, RuntimeError, ValueError, OverflowError) as exc:
        parser.exit(1, f"启动失败：{exc}\n")
    with server:
        url = f"http://{server.address}/"
        print(f"Code Graph: {url}", flush=True)
        if not args.no_browser:
            threading.Timer(0.2, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
