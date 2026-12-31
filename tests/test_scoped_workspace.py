import json
import shutil
import unittest
from os import utime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from codegraph.__main__ import Workbench
from codegraph.agent_api import AgentQuery
from codegraph.frontend import RUNNER
from codegraph.scoped_workspace import ScopedWorkspace


class ScopedWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def write(self, name, source):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")

    def test_selection_metadata_uses_live_source_times(self):
        self.write("app/entry.py", "def run():\n    return 1\n")
        self.write("app/internal/newer.py", "answer = 42\n")
        self.write("outside/main.py", "answer = 0\n")
        origin = "http://127.0.0.1:8765"
        start = 1_720_000_000
        for offset, path in enumerate(("app/entry.py", "app/internal/newer.py", "outside/main.py")):
            utime(self.root / path, (start + offset, start + offset))
        workspace = ScopedWorkspace(self.root)

        def timestamp(index, node_id):
            return AgentQuery(index, origin, {"id": [node_id]}).respond("metadata")["modifiedAt"]

        self.assertEqual(timestamp(workspace.catalog, "d:app"), (start + 1) * 1_000)
        self.assertEqual(timestamp(workspace.catalog, "f:app/entry.py"), start * 1_000)
        index = workspace.analyze("f:app/entry.py", 2)
        run = next(node for node in index.nodes.values() if node["name"] == "run")
        utime(self.root / "app/entry.py", (start + 3, start + 3))
        self.assertEqual(timestamp(index, run["id"]), (start + 3) * 1_000)
        (self.root / "app/entry.py").unlink()
        self.assertIsNone(timestamp(index, run["id"]))

    def test_catalog_outlives_a_view_budget_and_preserves_scope_cache(self):
        for number in range(170):
            self.write(f"large/mod_{number:03}.py", f"value = {number}\n")
        self.write("z_package/entry.py", "from common.worker import run\n\ndef launch():\n    return run()\n")
        self.write("common/worker.py", "def run():\n    return 1\n")
        with patch("codegraph.scoped_workspace.index_workspace", side_effect=AssertionError("semantic work on open")):
            workspace = ScopedWorkspace(self.root)
        empty = workspace.catalog
        self.assertEqual(empty.graph["scope"]["catalogFiles"], 172)
        self.assertEqual(empty.graph["scope"]["indexedFiles"], 0)
        self.assertFalse(empty.graph["calls"])
        self.assertEqual(empty.preview("f:z_package/entry.py")["lines"][-1], "    return run()")

        selected, total, covered, _ = workspace.select("d:large", 2)
        self.assertEqual((len(selected["python"]), total, covered), (160, 170, 160))
        opened = workspace.analyze("f:z_package/entry.py", 2)
        edge, = opened.graph["calls"]
        self.assertEqual(opened.nodes[edge["target"]]["path"], "common/worker.py")
        self.assertEqual(opened.nodes["f:large/mod_169.py"]["analysisState"], "catalog")
        elsewhere = workspace.analyze("f:large/mod_169.py", 2)
        self.assertEqual(elsewhere.nodes["f:z_package/entry.py"]["analysisState"], "catalog")
        self.assertNotEqual(opened.identity["revision"], elsewhere.identity["revision"])
        self.assertIs(workspace.analyze("f:z_package/entry.py", 2), opened)

    def test_browser_and_agent_share_scope_and_refresh_invalidates_it(self):
        self.write("app/entry.py", "def run():\n    return 1\n")
        self.write("unvisited/last.py", "answer = 42\n")
        server = self.enterContext(Workbench(0, self.root, scope_factory=ScopedWorkspace))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        origin = f"http://{server.address}"

        def get(route, **params):
            with urlopen(f"{origin}{route}?{urlencode(params)}", timeout=10) as response:
                return json.load(response)

        def post(route, data):
            request = Request(origin + route, data=json.dumps(data).encode(),
                              headers={"Content-Type": "application/json", "Origin": origin})
            with urlopen(request, timeout=15) as response:
                return json.load(response)

        catalog = get("/api/project")
        identity = {"project": catalog["project"]["id"], "generation": catalog["scope"]["generation"]}
        self.assertEqual(get("/api/v1/search", q="last.py")["results"][0]["node"]["id"], "f:unvisited/last.py")
        self.assertEqual(get("/api/v1/source", id="f:unvisited/last.py")["source"]["lines"], ["answer = 42"])
        scoped = post("/api/v1/analyze", {**identity, "id": "d:app"})
        self.assertEqual(scoped["scope"]["scopeIndexed"], 1)
        self.assertEqual(get("/api/v1/project")["scope"], scoped["scope"])
        self.assertEqual(get("/api/v1/search", q="run", kind="function")["total"], 1)
        self.assertEqual(get("/api/project")["project"]["revision"], scoped["project"]["revision"])
        with self.assertRaises(HTTPError) as stale_batch:
            post("/api/v1/analyze", {**identity, "id": "d:app", "nextBatch": True,
                                     "revision": catalog["project"]["revision"]})
        self.assertEqual(stale_batch.exception.code, 409)
        refreshed = post("/api/project", {})
        self.assertEqual(refreshed["scope"]["indexedFiles"], 0)
        with self.assertRaises(HTTPError) as stale:
            post("/api/v1/analyze", {**identity, "id": "d:app"})
        self.assertEqual(stale.exception.code, 409)

    @unittest.skipUnless(shutil.which("node") and (RUNNER.parent.parent / "node_modules/typescript/package.json").is_file(),
                         "Install TypeScript with npm ci")
    def test_web_scope_follows_relative_import_to_backend_request(self):
        self.write("web/tsconfig.json", '{"extends":"./tsconfig.base"}')
        self.write("web/tsconfig.base.json", '{"compilerOptions":{"paths":{"@/*":["./*"]}}}')
        self.write("web/page/main.ts", 'import { fetchItems } from "@/api/client";\nexport function load() { return fetchItems(); }\n')
        self.write("web/api/client.ts", 'import { send } from "./fetch.js";\nexport function fetchItems() { return send("/api/items"); }\n')
        self.write("web/api/fetch.ts", 'export function send(path: string) { return fetch(path); }\n')
        self.write("backend/routes.py", 'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/api/items")\ndef get_items(): return []\n')
        self.write("other/page.ts", "export const unused = 1;\n")
        workspace = ScopedWorkspace(self.root, frontend_scope=Path("web"))
        graph = workspace.analyze("f:web/page/main.ts", 2)
        request, = graph.graph["requests"]
        self.assertEqual(graph.nodes[request["source"]]["path"], "web/api/client.ts")
        self.assertEqual(graph.nodes[request["target"]]["path"], "backend/routes.py")
        self.assertEqual(graph.nodes["f:other/page.ts"]["analysisState"], "catalog")
