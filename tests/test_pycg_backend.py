import unittest
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from unittest.mock import patch

from codegraph.agent_api import AgentQuery
from codegraph.indexer import index_project
from codegraph.pycg_backend import VERSION


FIXTURE = Path(__file__).resolve().parents[1] / "tools" / "fixtures"


class PycgBackendTest(unittest.TestCase):
    def test_falls_back_when_the_package_is_unavailable(self):
        with patch("codegraph.pycg_backend.distribution", side_effect=PackageNotFoundError("pycg")):
            index = index_project(FIXTURE)
        self.assertEqual(index.analyzer["id"], "python-ast")
        self.assertTrue(index.graph["calls"])
        self.assertTrue(any("未安装 PyCG" in warning for warning in index.graph["warnings"]))

    def test_default_graph_and_candidate_query_use_pycg(self):
        try:
            installed = version("pycg")
        except PackageNotFoundError:
            self.skipTest("PyCG is installed via requirements.txt")
        if installed != VERSION:
            self.skipTest(f"Requires PyCG {VERSION}")
        index = index_project(FIXTURE)
        self.assertEqual(index.analyzer["id"], "pycg", index.graph["warnings"])
        nodes = {node["qualified"]: node["id"] for node in index.graph["nodes"]}
        apply_id = nodes["pycg_sample.apply"]
        factory_id = nodes["pycg_sample.use_factory"]
        caller_id = nodes["pycg_sample.use_callback"]
        self.assertTrue(any(site["source"] == caller_id and site["target"] == apply_id
                            and site["analyzer"] == "pycg" for site in index.graph["calls"]))
        self.assertFalse(any(site["source"] == apply_id and site["target"] == factory_id
                             for site in index.graph["calls"]))
        query = AgentQuery(index, "http://127.0.0.1:8765", {"id": [apply_id]})
        edge = next(edge for edge in query.respond("dispatch")["edges"] if edge["source"] == factory_id)
        self.assertEqual((edge["status"], edge["analyzer"], edge["evidence"]["start"]), ("candidate", "pycg", 16))
        self.assertTrue(any(site["source"] == apply_id for site in index.dispatch(factory_id)))
