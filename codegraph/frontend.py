"""Build a Code Graph index from a read-only JavaScript and TypeScript snapshot."""

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .indexer import discover, is_link


EXTENSIONS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
TYPESCRIPT = frozenset({".ts", ".tsx", ".mts", ".cts"})
MAX_FILES = 1200
TIMEOUT = 30
RUNNER = Path(__file__).with_name("typescript_runner.cjs")


@dataclass
class FrontendIndex:
    nodes: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    imports: list = field(default_factory=list)
    references: list = field(default_factory=list)
    native_calls: list = field(default_factory=list)
    requests: list = field(default_factory=list)
    handlers: list = field(default_factory=list)
    rewrites: list = field(default_factory=list)
    framework: list = field(default_factory=list)
    entries: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    version: str | None = None

    @property
    def analyzers(self):
        languages = sorted({node["language"] for node in self.nodes.values()})
        capabilities = ["source", "calls", "imports", "references", "request"] if self.version else ["source"]
        if self.framework:
            capabilities.extend(["render", "event", "route"])
        return [{"id": "typescript", "language": language, "available": bool(self.version),
                 "capabilities": capabilities, **({"version": self.version} if self.version else {})}
                for language in languages]


def configs_for(root, documents):
    folders = {parent for name in documents for parent in PurePosixPath(name).parents}
    configs = {}
    for folder in sorted(folders):
        directory = root / folder
        files = set(directory.glob("tsconfig*.json")) | {directory / "jsconfig.json", directory / "package.json"}
        for file in sorted(files):
            if len(configs) >= 200:
                return configs
            try:
                if not is_link(file) and file.is_file() and file.stat().st_size <= 32_000:
                    configs[file.relative_to(root).as_posix()] = file.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                continue
    return configs


def scan(root, scope=None, *, paths=None, native_bindings=False):
    target = (root / scope).resolve(strict=True) if scope else root
    if not target.is_dir() or not target.is_relative_to(root):
        raise ValueError("前端扫描目录必须位于项目内")
    warnings = []
    if paths is None:
        relative = target.relative_to(root)
        paths, warnings = discover(target, EXTENSIONS, limit=MAX_FILES, language="JS/TS")
        if scope:
            warnings = [f"{relative.as_posix()}：{warning}" for warning in warnings]
        paths = [(relative / path).as_posix() for path in paths]
    index = FrontendIndex(warnings=warnings)
    documents = {}
    for path in paths:
        try:
            text = (root / path).read_text(encoding="utf-8-sig")
            documents[path] = text
            error = ""
        except (OSError, UnicodeError):
            text = ""
            error = "前端源码无法按 UTF-8 读取"
        parts = PurePosixPath(path)
        language = "typescript" if parts.suffix.lower() in TYPESCRIPT else "javascript"
        index.sources[path] = text.splitlines()
        file_id = f"f:{path}"
        index.nodes[file_id] = {"id": file_id, "kind": "file", "language": language, "name": parts.name,
                                "qualified": path, "path": path, "line": 1, "end": len(index.sources[path]),
                                "parent": None, "group": f"g:{parts.parts[0]}", "doc": "", "error": error}
    if not documents:
        return index

    node = shutil.which("node")
    if not node or not (RUNNER.parent.parent / "node_modules/typescript/package.json").is_file():
        index.warnings.append("JS/TS 文件可浏览。安装 Node.js 后请在 Code Graph 目录运行 npm ci，再刷新蓝图。")
        return index
    try:
        payload = json.dumps({"documents": documents, "configs": configs_for(root, documents),
                              "nativeBindings": native_bindings}, ensure_ascii=False)
        response = subprocess.run([node, str(RUNNER)], input=payload.encode("utf-8"), capture_output=True,
                                  cwd=RUNNER.parent, timeout=TIMEOUT, check=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        report = json.loads(response.stdout)
    except subprocess.TimeoutExpired:
        index.warnings.append("JS/TS 语义分析超时，已保留文件结构。")
        return index
    except (OSError, subprocess.CalledProcessError, UnicodeError, ValueError):
        index.warnings.append("JS/TS 语义分析失败，已保留文件结构。")
        return index

    index.version = report["version"]
    for path, error in report["errors"].items():
        index.nodes[f"f:{path}"]["error"] = error
    for symbol in report["symbols"]:
        file = index.nodes[f"f:{symbol['path']}"]
        index.nodes[symbol["id"]] = {**symbol, "group": file["group"], "language": file["language"], "doc": ""}
    index.calls = report["calls"]
    index.imports = report["imports"]
    index.references = report["references"]
    index.native_calls = report["nativeCalls"]
    index.requests = report["requests"]
    index.handlers = report["handlers"]
    index.rewrites = report["rewrites"]
    index.framework = report["framework"]
    index.entries = report["entries"]
    if report["limited"]:
        index.warnings.append("已达到 JS/TS 符号或关系扫描上限。")
    return index
