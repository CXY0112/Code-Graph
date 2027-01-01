"""Expose the local Code Graph workbench to agent harnesses over MCP stdio."""

import argparse
import json
import re
from pathlib import Path
from threading import Thread
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .__main__ import create_workbench
from .agent_api import PREFIX


Direction = Literal["both", "dependencies", "dependents"]
Relation = Literal["all", "call", "import", "reference", "request", "render", "event", "route",
                   "read", "write", "column-read", "column-write", "lineage"]
JsonObject = dict[str, Any]


class WorkbenchError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class WorkbenchClient:
    def __init__(self, origin, expected_root=None):
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/?", origin)
        if not match or int(match[1]) > 65535:
            raise ValueError("Use a local workbench URL such as http://127.0.0.1:8765.")
        self.origin = origin.rstrip("/")
        self.expected_root = expected_root
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, route, *, params=None, payload=None):
        url = self.origin + PREFIX + route
        if params:
            url += "?" + urlencode(params)
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json", "Origin": self.origin} if data is not None else {}
        try:
            with self.http.open(Request(url, data, headers), timeout=120 if route == "analyze" else 10) as response:
                return json.load(response)
        except HTTPError as error:
            with error:
                try:
                    message = json.load(error)["error"]
                except (ValueError, KeyError, TypeError):
                    message = f"Workbench returned HTTP {error.code}."
            raise WorkbenchError(error.code, message) from None
        except (URLError, OSError, ValueError):
            raise WorkbenchError(503, "Code Graph workbench is unavailable. Check the local server and port.") from None

    def project(self):
        project = self.request("project")
        if self.expected_root is not None and Path(project["project"]["path"]) != self.expected_root:
            raise WorkbenchError(409, "The workbench no longer shows the project configured for this MCP server.")
        return project

    @staticmethod
    def identity(snapshot):
        return {"project": snapshot["project"]["id"], "revision": snapshot["project"]["revision"]}

    def analyze(self, snapshot, node, depth):
        scope = snapshot.get("scope")
        if scope is None:
            return snapshot
        return self.request("analyze", payload={**self.identity(snapshot), "generation": scope["generation"],
                                                "id": node, "depth": depth, "summary": True})

    def resolve(self, reference, depth=None):
        keys = ("project", "revision", "id", "kind", "qualified")
        if not all(isinstance(reference.get(key), str) and reference[key] for key in keys):
            raise ValueError("Use a complete node reference from Code Graph search or Copy reference.")
        snapshot = self.project()
        if reference["project"] != snapshot["project"]["id"]:
            raise WorkbenchError(409, "The node reference is from a different project.")
        if reference.get("api", self.origin + PREFIX) != self.origin + PREFIX:
            raise WorkbenchError(409, "The reference belongs to a different workbench URL.")
        params = {key: reference[key] for key in (*keys, "path", "line") if key in reference}
        try:
            result = self.request("resolve", params=params)
        except WorkbenchError as error:
            if error.status not in {404, 409} or "path" not in params or not snapshot.get("scope"):
                raise
            # A different view may have replaced the analyzed snapshot. Catalog paths are still searchable.
            self.analyze(snapshot, "f:" + params["path"], depth or 2)
            result = self.request("resolve", params=params)
        node, scope = result["node"], result.get("scope")
        if (depth is not None and scope and node.get("file") and not node.get("generated")
                and (node.get("analysisState") == "catalog" or scope["depth"] < depth)):
            self.analyze(result, node["id"], depth)
            result = self.request("resolve", params=params)
        return result


def build_server(client):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    server = FastMCP("Code Graph", log_level="WARNING", instructions=(
        "Analyze the local project and cite Code Graph evidence. For 'this node' or the current canvas selection, "
        "call get_canvas_selection and use its reference. Read it again when the user changes the selection. "
        "Start other queries with get_project or a copied node reference. "
        "Use analyze_scope on a file or directory to discover symbols outside the current scope. "
        "Call and import edges point from the dependency to its user. Candidate edges are inferred. "
        "Only call show_in_workbench when the user asks to show something on the canvas."
    ))
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    scoped = ToolAnnotations(destructiveHint=False, openWorldHint=False)

    @server.tool(annotations=read_only)
    def get_project() -> JsonObject:
        """Return the current project, entry points, analyzers, analysis coverage, and workbench URL."""
        return {**client.project(), "workbench": client.origin + "/"}

    @server.tool(annotations=read_only)
    def get_canvas_selection(view: str = "") -> JsonObject:
        """Read the current node or block from a linked canvas. If multiple tabs are linked, choose a returned view ID."""
        snapshot = client.project()
        return client.request("ui/selection", params={"project": snapshot["project"]["id"], "view": view})

    @server.tool(annotations=read_only)
    def search_symbols(query: str, kind: str = "", language: str = "", limit: int = 20) -> JsonObject:
        """Search catalog paths or analyzed symbols. Returns reusable node references."""
        snapshot = client.project()
        return client.request("search", params={**client.identity(snapshot), "q": query, "kind": kind,
                                                "language": language, "limit": limit})

    @server.tool(annotations=scoped)
    def analyze_scope(target: str, depth: int = 2) -> JsonObject:
        """Analyze a file or directory by its project-relative path or exact node ID, then search for symbols."""
        snapshot = client.project()
        path = target.replace("\\", "/").removeprefix("./").rstrip("/")
        if ":" in path:
            return client.analyze(snapshot, path, depth)
        for prefix in ("f:", "d:"):
            try:
                return client.analyze(snapshot, prefix + path, depth)
            except WorkbenchError as error:
                if error.status != 404 or prefix == "d:":
                    raise

    @server.tool(annotations=scoped)
    def get_relations(reference: JsonObject, direction: Direction = "both", kind: Relation = "all",
                      depth: int = 1, limit: int = 24) -> JsonObject:
        """Trace dependencies and dependents from a node reference. Returns evidence and candidate status."""
        resolved = client.resolve(reference, max(2, depth))
        return client.request("relations", params={**client.identity(resolved), "id": resolved["node"]["id"],
                                                  "direction": direction, "kind": kind, "depth": depth, "limit": limit})

    @server.tool(annotations=scoped)
    def read_source(reference: JsonObject, line: int | None = None) -> JsonObject:
        """Read a source window and return an exact source link. A relocated reference defaults to the current definition."""
        resolved = client.resolve(reference)
        params = {**client.identity(resolved), "id": resolved["node"]["id"]}
        location = resolved.get("line") if line is None else line
        if location is not None:
            params["line"] = location
        return client.request("source", params=params)

    @server.tool(annotations=scoped)
    def show_in_workbench(reference: JsonObject, direction: Direction = "both", kind: Relation = "all",
                          depth: int = 1, view: str = "") -> JsonObject:
        """Highlight evidence in the reference's linked tab or the only linked canvas. Always return a portable link."""
        resolved = client.resolve(reference, max(2, depth))
        current = resolved["reference"]
        source_link = current["open"]
        query = urlsplit(source_link).fragment.removeprefix("node?")
        filters = {"direction": direction, "relation": kind, "depth": depth}
        link = f"{client.origin}/#evidence?{query}&{urlencode(filters)}"
        view = view or reference.get("view")
        result = {"open": link, "sourceOpen": source_link, "status": "link"}
        if not isinstance(view, str) or not view:
            target = client.request("ui/selection", params={"project": current["project"]})
            view = target.get("view")
            if not view:
                if target["status"] == "multiple":
                    return {**result, "message": "Several canvases are linked. Choose a view from get_canvas_selection."}
                return result
        try:
            presentation = client.request("ui/present", payload={
                **{key: value for key, value in current.items() if key not in {"api", "open"}},
                **filters, "view": view,
            })
        except WorkbenchError as error:
            if error.status != 404:
                raise
            return {**result, "message": str(error)}
        return {**presentation, **result, "status": "queued"}

    return server


def main():
    parser = argparse.ArgumentParser(description="Run the Code Graph MCP server over stdio.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--project", type=Path, help="Host a project without opening a browser.")
    mode.add_argument("--workbench", help="Attach to an existing workbench at http://127.0.0.1:PORT.")
    parser.add_argument("--port", type=int, help="Optional fixed port for --project.")
    args = parser.parse_args()
    if args.workbench and args.port is not None:
        parser.error("--port applies to --project.")
    try:
        if args.workbench:
            build_server(WorkbenchClient(args.workbench)).run()
            return
        project = args.project.expanduser().resolve(strict=True)
        with create_workbench(args.port if args.port is not None else 0, project) as workbench:
            client = WorkbenchClient(f"http://{workbench.address}", project)
            server = build_server(client)
            thread = Thread(target=workbench.serve_forever, daemon=True)
            thread.start()
            try:
                server.run()
            finally:
                workbench.shutdown()
                thread.join()
    except ModuleNotFoundError as error:
        if error.name != "mcp":
            raise
        parser.exit(1, "Install the Agent dependencies with python -m pip install -r requirements-mcp.txt.\n")
    except (OSError, RuntimeError, ValueError, OverflowError) as error:
        parser.exit(1, f"Code Graph MCP: {error}\n")


if __name__ == "__main__":
    main()
