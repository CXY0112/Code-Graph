import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from codegraph.__main__ import Workbench


class AgentApiTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        (self.root / "app").mkdir()
        (self.root / "app" / "api.py").write_text(
            "from worker import work\n\ndef serve():\n    return work()\n", encoding="utf-8")
        (self.root / "worker.py").write_text(
            "def leaf():\n    return 1\n\ndef work():\n    return leaf()\n", encoding="utf-8")
        self.server = self.enterContext(Workbench(0, self.root))
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.origin = f"http://{self.server.address}"

    def get(self, route, **params):
        with urlopen(f"{self.origin}{route}?{urlencode(params)}", timeout=4) as response:
            return json.load(response)

    def test_same_nodes_and_call_site_as_page(self):
        page = self.get("/api/project")
        overview = self.get("/api/v1/project")
        self.assertEqual(overview["project"], page["project"])
        self.assertEqual(overview["analyzer"]["language"], "python")
        folder = self.get("/api/v1/search", q="app", kind="folder")["results"][0]
        self.assertIn(folder["node"], page["folders"])
        children = self.get("/api/v1/node", id=folder["node"]["id"])["children"]
        self.assertEqual([child["node"]["id"] for child in children], ["f:app/api.py"])
        serve = self.get("/api/v1/search", q="serve", kind="function")["results"][0]
        self.assertIn(serve["node"], page["nodes"])
        serve_id = serve["node"]["id"]
        graph = self.get("/api/v1/relations", id=serve_id, direction="dependencies", depth=2, kind="call")
        self.assertEqual([edge["distance"] for edge in graph["edges"]], [1, 2])
        first = graph["edges"][0]
        self.assertEqual(first["target"], serve_id)
        self.assertEqual(first["status"], "resolved")
        self.assertEqual(first["evidence"]["start"], 4)
        self.assertIn((serve_id, first["source"], 4, "work"),
                      [(site["source"], site["target"], site["line"], site["label"]) for site in page["calls"]])
        self.assertEqual(first["evidence"]["column"], 11)
        limited = self.get("/api/v1/relations", id=serve_id, direction="dependencies", depth=2, limit=1)
        self.assertTrue(limited["truncated"])
        parameters = dict(parse_qs(urlsplit(first["evidence"]["open"]).fragment.removeprefix("node?")))
        reference = self.get("/api/v1/resolve", **{key: values[0] for key, values in parameters.items()})
        evidence = self.get("/api/v1/source", id=reference["node"]["id"], line=reference["line"])
        self.assertEqual(evidence["source"]["lines"][0].strip(), "return work()")
        work_id = first["source"]
        caller = self.get("/api/v1/relations", id=work_id, direction="dependents", kind="call")["edges"][0]
        self.assertEqual(caller["target"], serve_id)
        imports = self.get("/api/v1/relations", id="f:app/api.py", direction="dependencies", kind="import")["edges"]
        self.assertEqual(imports[0]["source"], "f:worker.py")

    def test_reference_relocates_after_refresh(self):
        reference = self.get("/api/v1/search", q="serve")["results"][0]["reference"]
        path = self.root / "app" / "api.py"
        path.write_text("# moved\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        req = Request(f"{self.origin}/api/project", data=b"{}",
                      headers={"Content-Type": "application/json", "Origin": self.origin})
        with urlopen(req, timeout=4):
            pass
        with self.assertRaises(HTTPError) as old:
            self.get("/api/v1/node", **reference)
        self.assertEqual(old.exception.code, 409)
        recovered = self.get("/api/v1/resolve", **reference)
        self.assertTrue(recovered["relocated"])
        self.assertEqual(recovered["line"], reference["line"] + 1)
        self.assertNotEqual(recovered["node"]["id"], reference["id"])
        with self.assertRaises(HTTPError) as wrong_project:
            self.get("/api/v1/resolve", **{**reference, "project": "another-project"})
        self.assertEqual(wrong_project.exception.code, 409)
