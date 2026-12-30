import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codegraph.agent_api import AgentQuery
from codegraph.frontend import RUNNER, scan
from codegraph.workspace import index_workspace


class FrontendWorkspaceTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, path, source):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")

    def require_typescript(self):
        if not shutil.which("node") or not (RUNNER.parent.parent / "node_modules/typescript/package.json").is_file():
            self.skipTest("Install the TypeScript adapter dependency with npm ci")

    def test_semantic_symbols_import_alias_and_references(self):
        self.require_typescript()
        self.write("tsconfig.json", '{"extends":"./tsconfig.base.json"}')
        self.write("tsconfig.base.json", '{"compilerOptions":{"paths":{"@shared/*":["./shared/*"]}}}')
        self.write("shared/math.ts", "export function compute(x: number) { return x + 1; }\n")
        self.write("src/page.ts", 'import { compute } from "@shared/math";\n'
                   "export interface Result { total: number }\n"
                   "export const callback = compute;\n"
                   'export const mount = () => { const label = "中文"; return compute(2); };\n')
        index = index_workspace(self.root)
        self.assertIsNotNone(index.analyzer.get("version"), index.graph["warnings"])
        compute = next(node for node in index.nodes.values() if node["name"] == "compute")
        mount = next(node for node in index.nodes.values() if node["name"] == "mount")
        self.assertIn(("Result", "type"), {(node["name"], node["kind"]) for node in index.nodes.values()})
        self.assertTrue(any(site["source"] == "f:src/page.ts" and site["target"] == "f:shared/math.ts"
                            for site in index.graph["imports"]))
        call = next(site for site in index.graph["calls"] if site["source"] == mount["id"])
        self.assertEqual(call["target"], compute["id"])
        self.assertEqual(call["column"], len(index.sources["src/page.ts"][3].split("compute")[0].encode("utf-8")))
        self.assertTrue(any(site["target"] == compute["id"] and site["line"] == 3
                            for site in index.graph["references"]))

    def test_mixed_request_evidence_and_method_matching(self):
        self.require_typescript()
        self.write("ui/api.js", "export function api(path, options = {}) { return fetch(path, options); }\n")
        self.write("ui/page.ts", 'import { api } from "./api.js";\n'
                   'export function load() { return api("/api/catalog?size=10"); }\n'
                   'export function update() { return api("/api/catalog", {method: "POST"}); }\n'
                   'export function external() { return fetch("https://example.org/api/catalog"); }\n'
                   'export function dynamic(method: string) { return fetch("/api/catalog", {method}); }\n')
        self.write("server.py", "from http.server import BaseHTTPRequestHandler\n"
                   "from urllib.parse import urlsplit as split\n"
                   "class Handler(BaseHTTPRequestHandler):\n"
                   "    def do_GET(self):\n"
                   "        def operation():\n"
                   "            url = split(self.path)\n"
                   '            if url.path == "/api/catalog":\n'
                   "                return []\n"
                   "        return operation()\n"
                   "from fastapi import FastAPI\n"
                   "app = FastAPI()\n"
                   '@app.post("/api/catalog")\n'
                   "def update_catalog(): pass\n")
        index = index_workspace(self.root)
        edges = index.graph["requests"]
        self.assertEqual({site["label"] for site in edges}, {"GET /api/catalog", "POST /api/catalog"})
        self.assertEqual(len(edges), 2)
        load = next(node for node in index.nodes.values() if node["name"] == "load")
        query = AgentQuery(index, "http://127.0.0.1:8765", {"id": [load["id"]], "kind": ["request"]})
        result, = query.respond("relations")["edges"]
        self.assertEqual((result["kind"], result["status"], result["target"]), ("request", "resolved", load["id"]))
        self.assertEqual((result["evidence"]["path"], result["evidence"]["start"]), ("ui/page.ts", 2))
        self.assertEqual((result["transport"]["path"], result["transport"]["start"]), ("ui/api.js", 1))
        self.assertEqual((result["route"]["evidence"]["path"], result["route"]["evidence"]["start"]), ("server.py", 7))

        self.write("second_app.py", 'from fastapi import FastAPI\napp = FastAPI()\n'
                   '@app.get("/api/catalog")\ndef catalog(): pass\n')
        ambiguous = index_workspace(self.root)
        matches = [site for site in ambiguous.graph["requests"] if site["label"].startswith("GET")]
        self.assertEqual(len(matches), 2)
        self.assertTrue(all(site["dynamic"] for site in matches))

    def test_frontend_files_remain_browsable_without_node(self):
        self.write("app.tsx", "export function App() { return <main />; }\n")
        with patch("codegraph.frontend.shutil.which", return_value=None):
            result = scan(self.root)
        self.assertEqual(result.nodes["f:app.tsx"]["language"], "typescript")
        self.assertTrue(result.sources["app.tsx"])
        self.assertFalse(result.analyzers[0]["available"])
        self.assertTrue(any("npm ci" in warning for warning in result.warnings))

    def test_next_pages_jsx_events_and_mounted_python_routes(self):
        self.require_typescript()
        self.write("apps/web/package.json", '{"dependencies":{"next":"15.5.11","react":"19.2.1"}}')
        self.write("apps/other/unrelated.ts", "export function unrelated() {}\n")
        self.write("apps/web/next.config.ts", 'const base = "/studio";\n'
                   'const agent = process.env.AGENT_URL || "http://localhost:8000";\n'
                   'export default {basePath: base, rewrites() {return [{basePath: false, '
                   'source: `${base}/api/agent/:path*`, destination: `${agent}${base}/api/agent/:path*`}];}};\n')
        self.write("apps/web/src/app/layout.tsx", "export default function Layout() { return <main />; }\n")
        self.write("apps/web/src/app/page.tsx", 'import Link from "next/link";\n'
                   'import { Card } from "./Card";\n'
                   'export default function Home() { return <><Card /><Link href="/profile">Profile</Link></>; }\n')
        self.write("apps/web/src/app/(account)/profile/page.tsx", "export default function Profile() { return <div />; }\n")
        self.write("apps/web/src/app/Card.tsx", 'import { api } from "./api";\n'
                   'function open() { return api("/api/agent/catalog", { skipRewrite: true }); }\n'
                   'export function Card() { return <button onClick={open}>Open</button>; }\n')
        self.write("apps/web/src/app/api.ts", 'const prefix = process.env.NEXT_PUBLIC_APP_BASE_PATH || "";\n'
                   'function base(path: string) { return `${prefix}${path}`; }\n'
                   'export function api(url: string, opts?: { skipRewrite?: boolean }) {\n'
                   '  const rewrite = Boolean(window.name && !opts?.skipRewrite);\n'
                   '  const path = rewrite ? window.name : url;\n'
                   '  const { skipRewrite, ...transport } = opts ?? {};\n'
                   '  return fetch(base(path), { ...transport, headers: {} });\n'
                   '}\n')
        self.write("backend/router.py", 'from fastapi import APIRouter\n'
                   'routes = APIRouter(prefix="/catalog")\n'
                   '@routes.get("")\ndef get_catalog(): return []\n'
                   'unused = APIRouter(prefix="/studio/api/agent/catalog")\n'
                   '@unused.get("")\ndef unmounted(): return None\n')
        self.write("backend/app.py", "from fastapi import FastAPI\nfrom backend.router import routes as catalog\n"
                   'app = FastAPI()\napp.include_router(catalog, prefix="/studio/api/agent")\n')

        index = index_workspace(self.root, frontend_scope=Path("apps/web"))
        self.assertNotIn("apps/other/unrelated.ts", index.sources)
        node = {item["name"]: item for item in index.nodes.values()}
        edges = index.graph["framework"]
        self.assertIn(("route", node["/studio/"]["id"], node["Layout"]["id"]),
                      {(edge["kind"], edge["source"], edge["target"]) for edge in edges})
        self.assertTrue(any(edge["kind"] == "render" and edge["target"] == node["Card"]["id"] and edge["line"] == 3
                            for edge in edges))
        self.assertTrue(any(edge["kind"] == "event" and edge["target"] == node["open"]["id"]
                            for edge in edges))
        self.assertTrue(any(edge["kind"] == "route" and edge["target"] == node["/studio/profile"]["id"]
                            and edge["label"] == "页面跳转" for edge in edges))
        query = AgentQuery(index, "http://127.0.0.1:8765", {"id": [node["open"]["id"]], "kind": ["request"]})
        edge, = query.respond("relations")["edges"]
        self.assertEqual((edge["source"], edge["status"]), (node["get_catalog"]["id"], "resolved"))
        self.assertEqual([step["kind"] for step in edge["routing"]], ["rewrite", "include_router"])

    def test_next_route_handlers_resolve_parameterized_requests_as_candidates(self):
        self.require_typescript()
        self.write("package.json", '{"dependencies":{"next":"15.5.11"}}')
        self.write("app/page.tsx", 'export default function Page() { return <main />; }\n'
                   'export function request(id: string) { return fetch(`/api/items/${id}`); }\n')
        self.write("app/api/items/[id]/route.ts", 'export async function GET() { return {}; }\n')
        index = index_workspace(self.root)
        edge, = index.graph["requests"]
        self.assertEqual(edge["route"]["path"], "/api/items/[id]")
        self.assertEqual(edge["route"]["framework"], "Next.js")
        self.assertTrue(edge["dynamic"])
