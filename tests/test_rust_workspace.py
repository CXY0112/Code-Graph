import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from codegraph import rust
from codegraph.agent_api import AgentQuery
from codegraph.rust_project import CargoLayout, RustOptions
from codegraph.scoped_workspace import ScopedWorkspace
from codegraph.workspace import index_workspace


class RustWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def write(self, path, source):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")

    def require_analyzer(self):
        if not rust.executable():
            self.skipTest("Install rust-analyzer or set CODEGRAPH_RUST_ANALYZER")

    def test_rust_is_cataloged_even_without_analyzer(self):
        self.write("Cargo.toml", '[package]\nname="sample"\nversion="0.1.0"\n')
        self.write("src/lib.rs", "pub fn sample() -> i32 { 42 }\n")
        self.write("target/generated.rs", "pub fn generated() {}\n")
        workspace = ScopedWorkspace(self.root)
        self.assertEqual(workspace.catalog.nodes["f:src/lib.rs"]["language"], "rust")
        self.assertNotIn("f:target/generated.rs", workspace.catalog.nodes)
        with patch("codegraph.rust.executable", return_value=None):
            scoped = workspace.analyze("f:src/lib.rs", 2)
        self.assertFalse(scoped.analyzer["available"])
        self.assertEqual(scoped.preview("f:src/lib.rs")["lines"], ["pub fn sample() -> i32 { 42 }"])
        self.assertTrue(any("CODEGRAPH_RUST_ANALYZER" in warning for warning in scoped.graph["warnings"]))

    def test_lazy_view_resolves_local_crate_calls_separately_from_references(self):
        self.require_analyzer()
        self.write("Cargo.toml", '[workspace]\nmembers=["app", "calc"]\n[workspace.package]\nedition="2024"\n'
                   '[workspace.dependencies]\nengine={path="calc",package="calculator"}\n')
        self.write("app/Cargo.toml", '[package]\nname="app"\nversion="0.1.0"\nedition.workspace=true\n'
                   '[dependencies]\nengine.workspace=true\n')
        self.write("calc/Cargo.toml", '[package]\nname="calculator"\nversion="0.1.0"\nedition.workspace=true\n')
        self.write("app/src/lib.rs", 'use engine::value;\npub fn run() -> i32 {\n'
                   '    let _reference = value::<u8>;\n    let _label = "中文"; value::<u8>()\n}\n')
        self.write("calc/src/lib.rs", "pub fn value<T>() -> i32 { 42 }\n")
        self.write(".cargo/config.toml", '[build]\nrustc="must-not-be-invoked-by-code-graph"\n')
        workspace = ScopedWorkspace(self.root)
        scoped = workspace.analyze("f:app/src/lib.rs", 2)
        self.assertTrue(scoped.analyzer["available"], scoped.graph["warnings"])
        run = next(node for node in scoped.nodes.values() if node["name"] == "run")
        calls = [site for site in scoped.graph["calls"] if site["source"] == run["id"]]
        call, = calls
        self.assertEqual((call["line"], scoped.nodes[call["target"]]["path"]), (4, "calc/src/lib.rs"))
        source = scoped.sources["app/src/lib.rs"][3]
        self.assertEqual(call["column"], len(source.split("value")[0].encode("utf-8")))
        self.assertEqual({site["line"] for site in scoped.graph["references"] if site["source"] == run["id"]}, {3, 4})
        self.assertTrue(any(site["target"] == "f:calc/src/lib.rs" for site in scoped.graph["imports"]))
        self.assertEqual(scoped.nodes["f:calc/src/lib.rs"]["analysisProgress"]["reason"], "neighbor")

    def test_python_subprocess_keeps_source_span_and_ignores_unlaunched_command(self):
        self.require_analyzer()
        self.write("Cargo.toml", '[package]\nname="bridge"\nversion="0.1.0"\nedition="2021"\n')
        self.write("src/lib.rs", 'use std::process::Command;\npub fn run() {\n'
                   '    const SCRIPT: &str = r#"\nprint("workflow")\n"#;\n'
                   '    let _unused = Command::new("python3").args(["-c", "print(0)"]);\n'
                   '    let _result = Command::new("python3").args(["-c", SCRIPT]).output();\n}\n')
        index = index_workspace(self.root)
        run = next(node for node in index.nodes.values() if node["name"] == "run")
        query = AgentQuery(index, "http://127.0.0.1:8765", {"id": [run["id"]], "kind": ["call"]})
        edge, = [site for site in query.respond("relations")["edges"] if site.get("bridge")]
        self.assertEqual((edge["bridge"]["kind"], edge["bridge"]["export"], edge["evidence"]["start"]),
                         ("python-subprocess", "python3 -c", 7))
        self.assertEqual((edge["bridge"]["evidence"]["start"], edge["bridge"]["evidence"]["end"]), (3, 5))
        self.assertEqual((index.nodes[edge["source"]]["kind"], index.nodes[edge["source"]]["language"]), ("script", "python"))

    def test_pyo3_binding_disambiguates_same_named_functions_and_keeps_registration(self):
        self.write("Cargo.toml", '[package]\nname="sample"\nversion="0.1.0"\n[lib]\nname="_native"\n'
                   '[dependencies]\npyo3="0.24"\n')
        self.write("pyproject.toml", '[tool.maturin]\nmodule-name="pkg._native"\n')
        self.write("src/lib.rs", 'mod left;\nmod right;\n#[pymodule]\nfn _native(m: &Bound<PyModule>) {\n'
                   '    m.add_function(wrap_pyfunction!(left::calculate, m)?);\n}\n')
        self.write("src/left.rs", '#[pyfunction]\n#[pyo3(name = "sum_values")]\npub fn calculate() {}\n')
        self.write("src/right.rs", '#[pyfunction]\n#[pyo3(name = "sum_values")]\npub fn calculate() {}\n')
        self.write("client.py", 'from pkg._native import sum_values as total\n'
                   'from pkg._native import calculate\n\ndef run():\n    return total()\n\ndef ghost():\n    calculate()\n')
        workspace = ScopedWorkspace(self.root)
        with patch("codegraph.rust.executable", return_value=None):
            scoped = workspace.analyze("f:client.py", 2)
        calls = [site for site in scoped.graph["calls"] if site.get("analyzer") == "pyo3"]
        call, = calls
        result = AgentQuery(scoped, "http://127.0.0.1:8765", {"id": [call["source"]], "kind": ["call"]}).respond("relations")
        edge, = result["edges"]
        self.assertEqual((edge["evidence"]["path"], edge["evidence"]["start"]), ("client.py", 5))
        self.assertEqual(edge["bridge"]["export"], "pkg._native.sum_values")
        self.assertEqual((edge["bridge"]["evidence"]["path"], edge["bridge"]["evidence"]["start"]), ("src/lib.rs", 5))
        self.assertEqual((edge["bridge"]["implementation"]["path"], edge["bridge"]["implementation"]["start"]), ("src/left.rs", 3))

    def test_node_api_requires_import_or_native_loader_and_tracks_constructor(self):
        if not (Path(__file__).resolve().parents[1] / "node_modules/typescript/package.json").is_file():
            self.skipTest("Install frontend dependencies with npm ci")
        self.write("Cargo.toml", '[package]\nname="sample-addon"\nversion="0.1.0"\n[dependencies]\nnapi="3"\n')
        self.write("src/lib.rs", '#[napi]\npub struct Counter;\n#[napi]\nimpl Counter {\n'
                   '    #[napi(constructor)]\n    pub fn new() -> Self { Self }\n'
                   '    #[napi(js_name = "getValue")]\n    pub fn value(&self) -> i32 { 1 }\n}\n')
        self.write("app.ts", 'import { createRequire } from "node:module";\nconst nodeRequire = createRequire(__filename);\n'
                   'const lib = nodeRequire("./sample-addon.node");\n'
                   'export function run() { const counter = new lib.Counter(); return counter.getValue(); }\n'
                   'export function unrelated(lib: any) { return new lib.Counter(); }\n'
                   'export function unclear(input: any) { let lib = nodeRequire("./sample-addon.node"); '
                   'if (input) lib = input; return new lib.Counter(); }\n')
        workspace = ScopedWorkspace(self.root)
        with patch("codegraph.rust.executable", return_value=None):
            scoped = workspace.analyze("f:app.ts", 2)
        calls = [site for site in scoped.graph["calls"] if site.get("analyzer") == "node-api"]
        self.assertEqual({site["bridge"]["export"] for site in calls}, {"sample-addon.Counter", "sample-addon.Counter.getValue"})
        self.assertEqual({scoped.nodes[site["source"]]["name"] for site in calls}, {"run"})
        self.assertEqual({site["bridge"]["line"] for site in calls}, {5, 7})

    def test_relative_pyo3_reexport_in_maturin_python_source_folder(self):
        self.write("Cargo.toml", '[package]\nname="sample"\nversion="0.1.0"\n[dependencies]\npyo3="0.24"\n')
        self.write("pyproject.toml", '[build-system]\nbuild-backend="maturin"\n'
                   '[tool.maturin]\npython-source="python"\nmodule-name="pkg._native"\n')
        self.write("src/lib.rs", '#[pyfunction]\nfn first() {}\n#[pyfunction]\nfn second() {}\n'
                   '#[pymodule]\nmod _native {\n    #[pymodule_export]\n    use super::{first, second};\n}\n')
        self.write("python/pkg/__init__.py", 'from ._native import second as native_call\n')
        self.write("python/client.py", 'from pkg import native_call\n\ndef run():\n    native_call()\n')
        workspace = ScopedWorkspace(self.root)
        with patch("codegraph.rust.executable", return_value=None):
            scoped = workspace.analyze("f:python/client.py", 2)
        call, = [site for site in scoped.graph["calls"] if site.get("analyzer") == "pyo3"]
        self.assertEqual((call["bridge"]["line"], scoped.nodes[call["target"]]["name"]), (7, "second"))

    def test_cargo_profile_resolves_feature_gated_target_and_optional_local_dependency(self):
        self.require_analyzer()
        self.write("Cargo.toml", '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
                   '[features]\nhot=["dep:engine", "engine?/tuned"]\n'
                   '[target.\'cfg(all(windows, not(target_arch = "aarch64")))\'.dependencies]\n'
                   'engine={path="engine",optional=true}\n'
                   '[[bin]]\nname="tool"\npath="src/bin/tool.rs"\nrequired-features=["hot"]\n')
        self.write("src/lib.rs", '#[cfg(all(feature="hot", windows))]\npub fn run() { engine::fast(); }\n')
        self.write("src/bin/tool.rs", 'fn main() {}\n')
        self.write("engine/Cargo.toml", '[package]\nname="engine"\nversion="0.1.0"\nedition="2021"\n[features]\ntuned=[]\n')
        self.write("engine/src/lib.rs", '#[cfg(feature="tuned")]\npub fn fast() {}\n')
        paths = ["src/lib.rs", "src/bin/tool.rs"]
        inactive = CargoLayout(self.root, RustOptions(target="x86_64-pc-windows-msvc")).project(paths)["crates"]
        self.assertEqual([crate["display_name"] for crate in inactive if "display_name" in crate], ["app", "engine"])
        self.assertEqual(inactive[0]["deps"], [])
        active = RustOptions(("app/hot",), "x86_64-pc-windows-msvc")
        crates = CargoLayout(self.root, active).project(paths)["crates"]
        self.assertIn("tool", {crate["display_name"] for crate in crates})
        self.assertIn('feature="tuned"', next(crate for crate in crates if crate["display_name"] == "engine")["cfg"])
        scoped = ScopedWorkspace(self.root, rust_options=active).analyze("f:src/lib.rs", 2)
        self.assertTrue(any(scoped.nodes[site["target"]]["name"] == "fast" for site in scoped.graph["calls"]))
        linux = RustOptions(("app/hot",), "x86_64-unknown-linux-gnu")
        crates = CargoLayout(self.root, linux).project(paths)["crates"]
        self.assertEqual(crates[0]["deps"], [])

    def test_batches_progress_across_files_and_keep_preceding_relationships(self):
        self.require_analyzer()
        self.write("src/a.rs", 'fn first() { second(); }\nfn second() {}\n')
        self.write("src/z.rs", 'fn third() {}\n')
        workspace = ScopedWorkspace(self.root)
        with patch.dict("codegraph.scoped_workspace.ADAPTERS", {"rust": (rust.EXTENSIONS, 1)}), patch.object(rust, "MAX_FUNCTIONS", 1):
            initial = workspace.analyze("d:src", 2)
            self.assertEqual(initial.graph["scope"]["rust"]["pending"], 1)
            self.assertEqual(initial.nodes["f:src/a.rs"]["analysisProgress"]["functionsDone"], 1)
            self.assertEqual(initial.nodes["f:src/a.rs"]["analysisState"], "partial")
            self.assertTrue(initial.graph["calls"])
            middle = workspace.analyze("d:src", 2, next_batch=True)
            self.assertEqual(middle.nodes["f:src/a.rs"]["analysisState"], "indexed")
            final = workspace.analyze("d:src", 2, next_batch=True)
        self.assertEqual(final.graph["calls"], initial.graph["calls"])
        self.assertEqual(final.graph["scope"]["rust"]["indexed"], 2)
        self.assertFalse(final.graph["scope"]["rust"]["canContinue"])
        self.assertEqual(AgentQuery(final, "http://127.0.0.1:8765", {}).respond("project")["scope"]["rust"]["indexed"], 2)

    def test_macro_generated_call_requires_a_matching_expansion(self):
        self.write("src/lib.rs", "add_function!();\n")
        path, root = "src/lib.rs", self.root.resolve()
        index = rust.RustIndex()
        text = rust.document(root, path, index)
        server = Mock()
        server.request.return_value = {"name": "add_function!", "expansion": "pub fn generated() {}"}
        session = rust.RustSession(server, root, index, {path: text}, trusted=True)
        uri = (root / path).as_uri()
        span = {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 13}}
        node = session.macro_function(uri, path, span, {"name": "generated"})
        self.assertTrue(node["macroGenerated"])
        self.assertEqual((node["path"], node["line"]), (path, 1))
        self.assertIsNone(session.macro_function(uri, path, span, {"name": "unverified"}))
        server.request.assert_called_once_with("rust-analyzer/expandMacro", rust.port(uri, span["start"]))
