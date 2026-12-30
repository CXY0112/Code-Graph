import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from codegraph.agent_api import AgentQuery
from codegraph.indexer import index_project
from codegraph.precision import Precision, entry_points


class PythonStructureTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def write(self, path, contents):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents, encoding="utf-8")

    def test_nested_project_import_roots_and_isolation(self):
        for app in ("a", "b"):
            self.write(f"apps/{app}/pyproject.toml", '[tool.hatch.build.targets.wheel]\npackages = ["src"]\n')
            self.write(f"apps/{app}/src/__init__.py", "")
            self.write(f"apps/{app}/src/core.py", "def helper(): pass\n")
            self.write(f"apps/{app}/src/api.py", "from src.core import helper\ndef main(): helper()\n")
        self.write("pyproject.toml", '[tool.setuptools.packages.find]\nwhere = ["src"]\n')
        self.write("src/api.py", "from core import helper\ndef main(): helper()\n")
        self.write("src/core.py", "def helper(): pass\n")
        for root, paths in ((self.root, ("src/", "apps/a/src/", "apps/b/src/")),
                            (self.root / "apps/a", ("src/",))):
            index = index_project(root, use_pycg=False)
            self.assertEqual(len(index.graph["imports"]), len(paths))
            self.assertEqual(len(index.graph["calls"]), len(paths))
            self.assertEqual({(index.nodes[edge["source"]]["path"], index.nodes[edge["target"]]["path"])
                              for edge in index.graph["calls"]}, {(prefix + "api.py", prefix + "core.py") for prefix in paths})
            self.assertEqual(index.nodes["f:src/core.py"]["qualified"], "core" if root == self.root else "src.core")

    def test_data_identity_source_and_scope(self):
        self.write("writer/save.py", 'STATE = {"value": 0}\ndef save():\n    STATE["value"] = 7\n    open("cache.txt", "w")\n')
        self.write("reader/load.py", 'from writer.save import STATE as shared\ndef read():\n    open("cache.txt")\n    return shared["value"]\ndef unrelated(shared):\n    return shared["value"]\n')
        self.write("reader/other.py", 'STATE = {"value": -1}\ndef read(): return STATE["value"]\n')
        index = index_project(self.root, use_pycg=False)
        data = [node for node in index.nodes.values() if node["kind"] == "data"]
        self.assertEqual(len(data), 3)
        shared = next(node for node in data if node["path"] == "writer/save.py" and node["subtype"] == "field")
        query = AgentQuery(index, "http://127.0.0.1:8765", {"id": [shared["id"]]})
        edges = query.respond("relations")["edges"]
        self.assertEqual({(edge["kind"], edge["evidence"]["path"], edge["evidence"]["start"]) for edge in edges},
                         {("write", "writer/save.py", 1), ("write", "writer/save.py", 3), ("read", "reader/load.py", 4)})
        for edge in edges:
            self.assertEqual(edge["source" if edge["kind"] == "read" else "target"], shared["id"])
        self.assertEqual([node["name"] for node in entry_points(index, shared)], ["save", "read"])
        resource = next(node for node in data if node["subtype"] == "file-resource")
        self.assertEqual([node["name"] for node in entry_points(index, resource)], ["save", "read"])
        self.assertEqual(index.graph["calls"], [])

    def test_precision_budget_and_cache_do_not_drop_candidates(self):
        self.write("many.py", "".join(f"def entry_{i}(): pass\n" for i in range(13)))
        index = index_project(self.root, use_pycg=False)
        service = Precision()
        file = index.nodes["f:many.py"]
        held = Event()
        first_fn, second_fn = index.functions_by_file[file["id"]][:2]
        candidate = {"source": first_fn["id"], "target": second_fn["id"], "line": 1, "column": 4,
                     "endLine": 1, "endColumn": 8, "dynamic": True, "analyzer": "pycg"}
        index.candidate_calls = lambda: [candidate]

        def analyze(*args):
            held.wait(2)
            return {"definitions": [entry["qualified"] for entry in args[4]], "calls": {}}

        def wait_for(node):
            deadline = monotonic() + 3
            report = service.request(index, node, start=False)
            while report["status"] == "running" and monotonic() < deadline:
                sleep(.01)
                report = service.request(index, node, start=False)
            return report

        with patch("codegraph.precision.engine_path", return_value=self.root), patch.object(service, "analyze", side_effect=analyze):
            first = service.request(index, file, start=True)
            self.assertEqual((first["status"], first["uncached"], first["budget"]), ("running", 10, 25))
            held.set()
            self.assertEqual(wait_for(file)["status"], "complete")
            cached = service.request(index, file, start=True)
            self.assertEqual((cached["uncached"], cached["budget"]), (0, 0))
            self.assertEqual(index.candidates(), [candidate])
            uncached = next(node for node in index.nodes.values() if node["name"] == "entry_12")
            with patch.object(service, "analyze", side_effect=subprocess.TimeoutExpired("JARVIS", 2.5)):
                self.assertEqual(service.request(index, uncached, start=True)["budget"], 2.5)
                self.assertEqual(wait_for(uncached)["entries"][0]["result"], "timeout")
