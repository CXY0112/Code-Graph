# Code Graph

[简体中文](README.md)

**See the structure before reading the code.** Code Graph is a local workbench for exploring unfamiliar repositories. Start with folders and module relationships, then follow calls, requests, or data flow to the relevant source.

![Dark call graph for parcel_flow, showing main and checkout leading to create_order with its signature and call sites in the details pane](docs/images/call-trace-dark.jpg)

*The bundled parcel_flow example shows how order creation connects inventory, pricing, storage, and notifications.*

## Option 1 · Standalone workbench

Use Python 3.12 or later. These commands open the bundled example.

```powershell
git clone https://github.com/CXY0112/Code-Graph.git
cd Code-Graph
python -m pip install -r requirements.txt
python -m codegraph
```

To explore your own code, choose a local folder from **Open Project** or pass its path on the command line.

```powershell
python -m codegraph "D:\Projects\my-project"
```

The workbench listens on [127.0.0.1:8765](http://127.0.0.1:8765/) by default. Use `--port 8766` for another port or `--no-browser` to start the server only. The folder picker requires Tk and a desktop session. You can also enter the path directly.

## From directory to source

![Industrial-gray overview showing the project tree, dependencies around the orders module, and the selected folder details](docs/images/overview-light.jpg)

1. In the **overview**, find `main.py`, `routing`, and `orders`. Double-click `orders` to open its directory graph, then open `service.py` to inspect the file.
2. Select `create_order` and open its **call path** from the details pane. Select neighboring functions to inspect their signatures and relationships.
3. Open a **call site** to jump to the source line. Focus the current node to arrange its one-hop neighborhood on the same canvas, or temporarily hide nodes and groups.

Click the relation labels above the canvas to toggle them. The legend explains edge types and direction, and the minimap can be pinned. Pan with the middle mouse button, zoom with Ctrl + scroll, or drag nodes and groups to rearrange the canvas.

Use **整理蓝图** to arrange the items currently visible. When you reveal hidden items, nodes and groups that were explicitly hidden carry a **隐藏** badge. Select one to remove its mark. To read updated source files, choose **重新扫描当前项目** from the Open Project dialog.

## Supported relationships

| Language or data source | What you can explore |
| --- | --- |
| Python | Definitions, imports, calls, reads and writes of shared variables or constants, and file access with resolvable paths |
| C++ | Symbols, explicit calls, references, header dependencies, and pybind11 bindings with clangd |
| JavaScript / TypeScript | Imports, calls and references, React JSX components and events, Next.js App Router pages and layouts, and resolvable frontend-to-backend requests |
| Rust | Definitions, calls, references and imports with rust-analyzer, plus cross-language links through PyO3, Node-API, and embedded Python |
| MySQL / SQLite / Neo4j | SQL and Cypher queries and database reads and writes. SQL also supports column lineage, common ORM operations, and candidates for dynamically assembled queries. |

Code Graph first catalogs supported source paths across the repository. Opening a directory, file, or call path loads analysis for that scope and its resolvable dependencies. The canvas footer shows coverage. Recently analyzed scopes are cached, and files outside a local analysis budget remain searchable by path.

**Dynamic analysis** displays candidates inferred from source. Call and import arrows point toward the caller or importer. Data edges follow **writer → data → reader**. Use the source locations to verify relationships.

<details>
<summary>Analyzer setup and optional features</summary>

### Python and local refinement

Python uses PyCG 1.0.0 by default. The built-in AST analyzer supplies file structure, definitions, imports, and evidence for direct calls. It also provides fallback results when PyCG is unavailable. Runtime dispatch, reflection, and calls without a resolvable receiver have limited coverage.

Optional JARVIS refinement runs when you focus a Python function, data node, or file in dynamic mode. It accepts up to 10 function entry points. Each uncached entry adds 2.5 seconds to the budget, and the workbench warns when there are more than two. [Pinned JARVIS source](https://github.com/nuanced-dev/jarviscg/tree/c56c9d4c0a9ef23417934e710eb45b6b7ff19377)

```powershell
python -m pip install "jarviscg @ git+https://github.com/nuanced-dev/jarviscg.git@c56c9d4c0a9ef23417934e710eb45b6b7ff19377"
```

You can also point `CODEGRAPH_JARVIS_SOURCE` to the pinned version's `src` directory and restart the workbench.

### Frontend

Install Node.js and run `npm ci` at the repository root. Analysis covers relative imports and `tsconfig.json` path aliases. Request relationships include resolvable `fetch` calls and wrappers, Next.js Route Handlers, FastAPI routes, and Python standard-library route branches. Resolvable proxies and route mounts include source locations.

Use `--frontend-scope apps/web` to limit frontend scanning in a monorepo and keep backend analysis available.

### C++

Add clangd to PATH or set `CODEGRAPH_CLANGD`. Put `compile_commands.json` in the project root or under `build/`. The current C++ semantic analysis budget covers up to 80 source files and 300 functions per workspace.

With CMake and Ninja installed, you can run the bundled [Python/C++ example](examples/python_cpp/).

```powershell
python -m pip install pybind11
cmake -S examples/python_cpp -B examples/python_cpp/build -G Ninja "-Dpybind11_DIR=$(python -m pybind11 --cmakedir)"
python -m codegraph examples/python_cpp
```

### Rust

Add `rust-analyzer` to PATH or set `CODEGRAPH_RUST_ANALYZER`. The default mode reads local Cargo workspace metadata and path dependencies. It supports `--rust-feature crate/feature`, `--rust-no-default-features`, and `--rust-target`. You can continue analyzing large directories in batches from the canvas footer. [rust-analyzer installation](https://rust-analyzer.github.io/book/rust_analyzer_binary.html)

Use `--rust-trusted` only for a repository you trust. This mode uses local Cargo and cached dependencies for offline analysis and runs build scripts and procedural macros. [rust-analyzer workspace execution](https://rust-analyzer.github.io/book/security.html)

### SQL and Neo4j

Enable the data filter to see reads and writes. File and call-path views with column relations expose a column lineage filter for tracing table fields and query outputs. MySQL and SQLite use SQLGlot. A SQL file can declare its dialect with `-- dialect: mysql` or `-- dialect: sqlite`. Neo4j support covers `.cypher` files and queries extracted from Python driver calls. Common SQLAlchemy and Django queries link to their model definitions. Resolvable fragments of dynamic queries appear as candidates. Analysis reads source files and works without a running database.

</details>

## Option 2 · Agent tool (MCP)

The local stdio MCP server lets agents search paths and symbols, analyze a scope, inspect relationships, and read source evidence. It shares the workbench's analysis backend.

Install the Agent dependencies from the Code Graph checkout.

```powershell
python -m pip install -r requirements-mcp.txt
```

Start the standalone workbench and add the following to your harness's MCP settings. Replace the example script path with the path to your checkout. If your harness uses a different Python environment, provide the full path to the interpreter where you installed the dependencies.

```json
{
  "mcpServers": {
    "code-graph": {
      "command": "python",
      "args": ["D:/Projects/Code-Graph/codegraph_mcp.py", "--workbench", "http://127.0.0.1:8765"]
    }
  }
}
```

For Codex, use this `config.toml` entry.

```toml
[mcp_servers.code-graph]
command = "python"
args = ["D:/Projects/Code-Graph/codegraph_mcp.py", "--workbench", "http://127.0.0.1:8765"]
```

Choose a launch mode.

| Argument | Behavior |
| --- | --- |
| `--workbench http://127.0.0.1:8765` | Attach to a running workbench and share its project and current analysis scope. |
| `--project D:/Projects/my-project` | Let the harness host the local backend for that project. Open the URL returned by `get_project` whenever you need the browser UI. Add `--port 8766` to pin the port. |

**Connect the canvas to a conversation.** Enable **Agent 联动** in the top bar, select a node or group, and ask “What would changes to the current selection affect? Highlight the evidence on the canvas.” The agent can read your selection with `get_canvas_selection` and show the relationships and source in the same tab with `show_in_workbench`. Turning off the link stops sync in both directions. Copied references and evidence links also work independently. Re-enable the link after refreshing the page, opening another project, or rescanning.

Relationship results reflect the current scope. To investigate callers from a particular entry point, ask the agent to analyze the entry file before querying the target function. A `candidate` is an inferred relationship. The MCP process must be able to reach the workbench on the same machine. [Code Graph Skill](skills/code-graph/SKILL.md) · [Analysis API](skills/code-graph/references/api.md)

## What's new

- Run the standalone workbench or connect through local MCP to query the graph, read source, and open evidence views.
- The top-bar Agent link shares the current selection and highlights results in the same canvas. A brief pixel sweep marks activation.
- Focus lays out the one-hop neighborhood on the current canvas. Rearrange visible items in one click and spot explicitly hidden items by their badges.
- Evidence views include relationship filters, distinct external-file styling, and arrowheads aligned to their targets.

Next up is a clearer path from entry points to source, followed by tracing issues from test failures and stack traces.

[Apache-2.0 license](LICENSE)
