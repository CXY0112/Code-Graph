import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from codegraph.agent_api import AgentQuery
from codegraph.cpp import exports
from codegraph.workspace import index_workspace


class CppWorkspaceTest(unittest.TestCase):
    def analyze_with_clangd(self, files):
        if shutil.which(os.environ.get("CODEGRAPH_CLANGD") or "clangd") is None:
            self.skipTest("Configure clangd for the integration test")
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, text in files.items():
                (root / name).write_text(text, encoding="utf-8")
            commands = [{"directory": str(root), "file": str(root / name),
                         "arguments": ["clang++", "-std=c++17", "-c", str(root / name)]}
                        for name in files if name.endswith(".cpp")]
            (root / "compile_commands.json").write_text(json.dumps(commands), encoding="utf-8")
            return index_workspace(root)

    def test_binding_parser_accepts_explicit_module_exports(self):
        text = '''// PYBIND11_MODULE(ignored, m) { m.def("bad", &bad); }
        PYBIND11_MODULE(extension, m) {
            m.def("compute", &sample::compute, "help");
            m.def("callback", [] { return 1; });
        }'''
        self.assertEqual(list(exports(text)), [("extension", "compute", text.index("compute, "))])

    def test_workspace_keeps_cpp_files_without_clangd(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "first.cpp").write_text("int start() { return 1; }\n", encoding="utf-8")
            (root / "demo.py").write_text("def interface():\n    return 1\n", encoding="utf-8")
            with patch("codegraph.cpp.shutil.which", return_value=None):
                index = index_workspace(root)
        self.assertEqual(index.nodes["f:first.cpp"]["language"], "cpp")
        self.assertEqual(index.nodes["f:demo.py"]["language"], "python")
        self.assertTrue(any("未找到 clangd" in warning for warning in index.graph["warnings"]))

    def test_clangd_symbols_cross_file_calls_and_other_references(self):
        index = self.analyze_with_clangd({
            "first.cpp": '#include "second.hpp"\nint start() { return other(); }\n',
            "second.hpp": 'int other();\n',
            "second.cpp": '#include "second.hpp"\nint other() { return 1; }\nauto callback() { return &other; }\n',
        })
        self.assertTrue(index.graph["analyzers"][0]["available"], index.graph["warnings"])
        caller = next(node for node in index.nodes.values() if node["name"] == "start")
        query = AgentQuery(index, "http://127.0.0.1:8765", {"id": [caller["id"]], "kind": ["call"]})
        result = query.respond("relations")
        relation = next(edge for edge in result["edges"] if index.nodes[edge["source"]]["name"] == "other")
        self.assertEqual(relation["evidence"]["start"], 2)
        self.assertTrue(any(edge["line"] == 3 and index.nodes[edge["target"]]["name"] == "other"
                            for edge in index.graph["references"]))
        self.assertFalse(any(index.nodes[edge["source"]]["name"] == "callback" for edge in index.graph["calls"]))
        self.assertTrue(any(edge["target"] == "f:second.hpp" for edge in index.graph["imports"]))

    def test_pybind11_bridge_has_python_call_and_cpp_binding_evidence(self):
        index = self.analyze_with_clangd({
            "native.cpp": '#define PYBIND11_MODULE(name, m) void name(Binder m)\n'
                          'struct Binder { void def(const char*, int (*)(int)) {} };\n'
                          'int increment(int value) { return value + 1; }\n'
                          'PYBIND11_MODULE(native_math, m) { m.def("increment", &increment); }\n',
            "app.py": 'from native_math import increment as inc\n\n'
                      'def start():\n    return inc(41)\n\n'
                      'def shadow(inc):\n    return inc(1)\n',
        })
        caller = next(node for node in index.nodes.values() if node["name"] == "start")
        query = AgentQuery(index, "http://127.0.0.1:8765", {"id": [caller["id"]]})
        relation = next(edge for edge in query.respond("relations")["edges"] if "bridge" in edge)
        self.assertEqual((relation["bridge"]["export"], index.nodes[relation["source"]]["language"]),
                         ("native_math.increment", "cpp"))
        self.assertEqual(relation["evidence"]["path"], "app.py")
        self.assertEqual(relation["bridge"]["evidence"]["start"], 4)
        self.assertFalse(any("bridge" in item and index.nodes[item["source"]]["name"] == "shadow"
                             for item in index.graph["calls"]))
