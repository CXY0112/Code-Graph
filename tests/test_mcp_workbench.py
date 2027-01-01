import asyncio
import os
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from codegraph.mcp import WorkbenchClient, WorkbenchError

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ModuleNotFoundError as error:
    if error.name != "mcp":
        raise
    ClientSession = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(ClientSession is None, "install requirements-mcp.txt for the stdio integration test")
class McpWorkbenchTest(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def harness(self, *args):
        environment = {key: os.environ[key] for key in ("PYTHONPATH",) if key in os.environ}
        parameters = StdioServerParameters(command=sys.executable, args=[str(ROOT / "codegraph_mcp.py"), *args],
                                           cwd=ROOT.parent, env=environment)
        async with stdio_client(parameters) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()
            yield session

    async def call(self, harness, tool, **arguments):
        response = await harness.call_tool(tool, arguments)
        self.assertFalse(response.isError, response.content)
        self.assertIsNotNone(response.structuredContent)
        return response.structuredContent

    async def test_headless_and_existing_workbench_share_references_and_canvas(self):
        demo = str(ROOT / "examples" / "parcel_flow")
        async with asyncio.timeout(60), self.harness("--project", demo) as headless:
            tools = await headless.list_tools()
            self.assertEqual({item.name for item in tools.tools}, {
                "get_project", "search_symbols", "analyze_scope", "get_relations", "read_source",
                "get_canvas_selection", "show_in_workbench",
            })
            project = await self.call(headless, "get_project")
            self.assertEqual(project["scope"]["indexedFiles"], 0)
            project_id = project["project"]["id"]
            origin = project["workbench"].rstrip("/")
            client = WorkbenchClient(origin)
            self.assertEqual((await self.call(headless, "get_canvas_selection"))["status"], "disconnected")
            canvas = client.request("ui/session", payload={"action": "connect", "project": project_id})
            other = client.request("ui/session", payload={"action": "connect", "project": project_id})

            async with self.harness("--workbench", origin) as attached:
                await self.call(attached, "analyze_scope", target="orders/service.py")
                search = await self.call(attached, "search_symbols", query="create_order", kind="function")
                reference = search["results"][0]["reference"]
                update = {**canvas, "action": "selection", "project": project_id, "revision": reference["revision"]}
                client.request("ui/session", payload={**update, "selectionSequence": 2,
                                                       "selection": search["results"][0]["node"]})
                client.request("ui/session", payload={**update, "selectionSequence": 1, "selection": None})
                await self.call(attached, "analyze_scope", target="notifications/mail.py")
                tabs = await self.call(attached, "get_canvas_selection")
                self.assertEqual(tabs["status"], "multiple")
                self.assertEqual({item["view"] for item in tabs["views"]}, {canvas["view"], other["view"]})
                self.assertEqual((await self.call(attached, "get_canvas_selection", **other))["status"], "empty")
                shared = await self.call(attached, "get_canvas_selection", **canvas)
                self.assertEqual(shared["status"], "selected")
                self.assertEqual(shared["selection"]["reference"], {**reference, **canvas})

                # Resolve and reanalyze when the current snapshot no longer contains the original symbol.
                relations = await self.call(headless, "get_relations", reference=reference, kind="call")
                self.assertEqual(relations["project"]["id"], project_id)
                self.assertTrue(relations["edges"])
                self.assertTrue(all(edge["evidence"]["open"].startswith(origin) for edge in relations["edges"]))
                self.assertIn("resolved", {edge["status"] for edge in relations["edges"]})
                source = await self.call(headless, "read_source", reference=reference)
                self.assertIn("def create_order", "\n".join(source["source"]["lines"]))
                await self.call(attached, "analyze_scope", target="main.py", depth=3)
                callers = await self.call(headless, "get_relations", reference=reference, direction="dependents", kind="call")
                self.assertIn("checkout", {item["node"]["name"] for item in callers["nodes"]})
                link = await self.call(attached, "show_in_workbench", reference=reference)
                self.assertEqual(link["status"], "link")
                reference = shared["selection"]["reference"]
                queued = await self.call(attached, "show_in_workbench", reference=reference, kind="call")
                self.assertEqual(queued["status"], "queued")
                poll = {"action": "poll", "project": project_id}
                view = client.request("ui/session", payload={**poll, **canvas})
                self.assertEqual(view["presentation"]["reference"]["open"], queued["sourceOpen"])
                self.assertTrue(view["presentation"]["edges"])
                fragment = urlsplit(queued["open"]).fragment
                self.assertTrue(fragment.startswith("evidence?"))
                portable = client.request("ui/evidence", params=dict(parse_qsl(fragment.removeprefix("evidence?"))))
                self.assertEqual(portable, view["presentation"])
                self.assertIsNone(client.request("ui/session", payload={**poll, **other})["presentation"])
                self.assertIsNone(client.request("ui/session", payload={**poll, **canvas, "after": view["sequence"]})["presentation"])
                client.request("ui/session", payload={**poll, **other, "action": "close"})
                self.assertEqual(await self.call(attached, "get_canvas_selection"), shared)
                automatic = await self.call(attached, "show_in_workbench", reference=search["results"][0]["reference"])
                self.assertEqual(automatic["status"], "queued")
                client.request("ui/session", payload={**update, "selectionSequence": 3, "selection": None})
                self.assertEqual((await self.call(attached, "get_canvas_selection"))["status"], "empty")
                client.request("ui/session", payload={**poll, **canvas, "action": "close"})
                self.assertEqual((await self.call(attached, "get_canvas_selection"))["status"], "disconnected")
                closed = await self.call(attached, "show_in_workbench", reference=reference)
                self.assertEqual(closed["status"], "link")
                with self.assertRaises(WorkbenchError) as error:
                    client.request("ui/session", payload={**poll, **canvas})
                self.assertEqual(error.exception.status, 404)
