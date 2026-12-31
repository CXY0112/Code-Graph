# Code Graph

[简体中文](README.md)

**See the structure before reading the code.** Code Graph is a local workbench for exploring unfamiliar repositories. Start with folders and module relationships, then follow calls, requests, or data flow to the relevant source.

![Dark call graph for parcel_flow, showing main and checkout leading to create_order with its signature and call sites in the details pane](docs/images/call-trace-dark.jpg)

*The bundled parcel_flow example shows how order creation connects inventory, pricing, storage, and notifications.*

## Quick start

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
3. Open a **call site** to jump to the source line. To reduce the visible scope, focus the current node or temporarily hide unrelated nodes and groups.

Click the relation labels above the canvas to toggle them. The legend explains edge types and direction, and the minimap can be pinned. Pan with the middle mouse button, zoom with Ctrl + scroll, or drag nodes and groups to rearrange the canvas.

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

## Share graph context with an agent

Select a node and copy its reference from the details pane. A local agent can use `/api/v1/` to search symbols, inspect relationships, and retrieve source evidence. The returned `open` links lead back to the canvas or source line. Keep the workbench running with the matching project open. [Code Graph Skill](skills/code-graph/SKILL.md) · [Analysis API](skills/code-graph/references/api.md)

## What's new

- Switch between retro pixel dark mode and industrial-gray light mode, with matching edge styles in the canvas and legend.
- Toggle relationships by clicking their labels. The wordmark has a signal-jitter effect that intensifies while hovered.
- Details show the file or folder name directly in the open action and display the source's last modified time.

Next up is a clearer path from entry points to source and closer integration with agent harnesses through graph queries, node references, and links back to the workbench.

[Apache-2.0 license](LICENSE)
