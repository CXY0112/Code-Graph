import textwrap
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from codegraph.indexer import index_project


class InstanceCallsTest(unittest.TestCase):
    def index(self, code):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "sample.py").write_text(textwrap.dedent(code), encoding="utf-8")
            return index_project(root, use_pycg=False)

    def edges(self, project, edges):
        return {(project.nodes[edge["source"]]["qualified"], project.nodes[edge["target"]]["qualified"])
                for edge in edges}

    def test_constructor_and_factory_attribute(self):
        project = self.index("""
            class Repository:
                @classmethod
                def create(cls) -> "Repository":
                    return cls()

                def close(self):
                    pass

            class Workspace:
                def __init__(self):
                    self.repository = Repository.create()

                def close(self):
                    self.repository.close()

            def serve():
                workspace = Workspace()
                try:
                    pass
                finally:
                    workspace.close()
        """)
        resolved = self.edges(project, project.graph["calls"])
        self.assertIn(("sample.serve", "sample.Workspace.close"), resolved)
        self.assertIn(("sample.Workspace.close", "sample.Repository.close"), resolved)

    def test_ambiguous_receivers_are_only_candidates(self):
        project = self.index("""
            class Base:
                def close(self):
                    pass

            class Derived(Base):
                def close(self):
                    pass

            def select(flag):
                if flag:
                    obj = Base()
                else:
                    obj = Derived()
                obj.close()

            def annotated(obj: Base):
                obj.close()

            def overwritten():
                obj = Base()
                obj = unknown_source()
                obj.close()
        """)
        nodes = {node["qualified"]: node["id"] for node in project.graph["nodes"]}
        resolved = self.edges(project, project.graph["calls"])
        for name in ("select", "annotated", "overwritten"):
            self.assertNotIn((f"sample.{name}", "sample.Base.close"), resolved)
            self.assertNotIn((f"sample.{name}", "sample.Derived.close"), resolved)

        for name in ("select", "annotated"):
            self.assertEqual(self.edges(project, project.dispatch(nodes[f"sample.{name}"])),
                             {(f"sample.{name}", "sample.Base.close"), (f"sample.{name}", "sample.Derived.close")})
        self.assertEqual(project.dispatch(nodes["sample.overwritten"]), [])
        self.assertEqual(self.edges(project, project.dispatch(nodes["sample.Derived.close"])),
                         {("sample.select", "sample.Derived.close"), ("sample.annotated", "sample.Derived.close")})
        self.assertIsNone(project.dispatch("f:sample.py"))


if __name__ == "__main__":
    unittest.main()
