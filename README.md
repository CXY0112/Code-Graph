# Code Graph

[English](README.en.md)

**先看结构，再读代码。** Code Graph 是一个本地代码图谱工作台。打开陌生仓库，先看目录和模块关系，再沿调用、请求或数据流追到具体源码。

![深色调用图，parcel_flow 的 main 沿 checkout 进入 create_order，右侧显示函数签名与调用点](docs/images/call-trace-dark.jpg)

*内置示例 parcel_flow。调用路径展示下单函数如何关联库存、定价、存储和通知。*

## 使用方式一 · 独立工作台

准备 Python 3.12 或更新版本。下面的命令会打开内置示例。

```powershell
git clone https://github.com/CXY0112/Code-Graph.git
cd Code-Graph
python -m pip install -r requirements.txt
python -m codegraph
```

分析自己的代码时，在工作台点击「打开项目」选择本地目录，或直接传入路径。

```powershell
python -m codegraph "D:\Projects\my-project"
```

工作台默认在 [127.0.0.1:8765](http://127.0.0.1:8765/) 运行。用 `--port 8766` 更改端口，或加 `--no-browser` 只启动服务。「浏览…」需要 Tk 和桌面会话，也可以直接输入路径。

## 从目录追到源码

![工业灰总览，左侧是项目树，中间是 orders 与其他模块的依赖，右侧显示文件夹详情](docs/images/overview-light.jpg)

1. 在**总览图**辨认 `main.py`、`routing` 和 `orders`。双击 `orders` 打开子目录图，再打开 `service.py` 进入文件视图。
2. 选中 `create_order`，从详情打开**调用路径**。在画布上点选关联函数，核对连线、签名和上下游。
3. 点击**调用点**跳到源码行。「聚焦当前节点」在当前画布保留一跳关系并重新排版，也可以暂时隐藏节点和块。

顶部可直接点文字筛选关系。左下角图例说明边的类型和方向，缩略图可点击固定。中键拖动画布、Ctrl + 滚轮缩放，也可以拖动节点和块重新布局。

点击「整理蓝图」重新排列当前可见的内容。用筛选栏的「隐藏」显示暂时隐藏的内容时，只有主动隐藏的节点和块会带「隐藏」角标，选中它即可取消标记。需要重新读取源码时，在「打开项目」中选择「重新扫描当前项目」。

## 可分析的关系

| 代码或数据 | 在图谱中可查看 |
| --- | --- |
| Python | 定义、导入、调用、共享变量与常量读写，以及可定位的文件访问 |
| C++ | clangd 解析的符号、显式调用、引用、头文件依赖，以及 pybind11 绑定 |
| JavaScript / TypeScript | 模块导入、调用与引用，React JSX 组件和事件，Next.js App Router 页面和布局，以及可定位的前后端请求 |
| Rust | rust-analyzer 解析的定义、调用、引用与导入，以及 PyO3、Node-API 和 Rust 内嵌 Python 的跨语言关系 |
| MySQL / SQLite / Neo4j | SQL 和 Cypher 查询、数据库资源读写。SQL 另支持列级血缘、常见 ORM 操作和可静态定位的动态拼接候选 |

工作台先索引全仓的受支持源码路径。打开子目录、文件或调用路径时，再分析当前范围及可定位的依赖。底栏显示覆盖进度，近期范围可复用缓存。超过局部预算的文件仍能从目录搜索。

「动态分析」显示静态推断出的候选关系。调用和导入的箭头指向使用者，数据流按「写入方 → 数据 → 读取方」显示。可以通过源码位置核对每条关系。

<details>
<summary>分析器配置与可选功能</summary>

### Python 与局部精查

Python 默认使用 PyCG 1.0.0，内置 AST 分析提供文件结构、定义、导入和直接调用证据。PyCG 缺失或失败时回退到内置分析器。运行时派发、反射和无法确定类型的调用覆盖有限。

可选的 JARVIS 用于动态模式下聚焦 Python 函数、数据或文件后的局部精查。每次最多 10 个函数入口，未缓存入口按每个 2.5 秒计入时间预算，超过 2 个时会提示等待时间可能较长。 [JARVIS 固定版本](https://github.com/nuanced-dev/jarviscg/tree/c56c9d4c0a9ef23417934e710eb45b6b7ff19377)

```powershell
python -m pip install "jarviscg @ git+https://github.com/nuanced-dev/jarviscg.git@c56c9d4c0a9ef23417934e710eb45b6b7ff19377"
```

也可将 `CODEGRAPH_JARVIS_SOURCE` 指向该版本源码的 `src` 目录，再重启工作台。

### 前端

安装 Node.js 后，在仓库根目录运行 `npm ci`。分析支持相对导入和 `tsconfig.json` 路径别名。请求关系覆盖可定位的 `fetch` 和请求封装、Next.js Route Handler、FastAPI 路由及 Python 标准库分支。可识别的代理和路由挂载也会提供源码位置。

多应用仓库可用 `--frontend-scope apps/web` 限定前端扫描目录，同时保留后端分析。

### C++

将 clangd 加入 PATH，或设置 `CODEGRAPH_CLANGD`。编译数据库 `compile_commands.json` 可放在项目根目录或 `build/` 下。当前每个工作区的 C++ 语义扫描上限为 80 个源码文件和 300 个函数。

安装 CMake、Ninja 后，可以运行仓库里的 [Python/C++ 样例](examples/python_cpp/)。

```powershell
python -m pip install pybind11
cmake -S examples/python_cpp -B examples/python_cpp/build -G Ninja "-Dpybind11_DIR=$(python -m pybind11 --cmakedir)"
python -m codegraph examples/python_cpp
```

### Rust

将 `rust-analyzer` 加入 PATH，或设置 `CODEGRAPH_RUST_ANALYZER`。默认使用本地 Cargo 工作区信息和路径依赖，支持 `--rust-feature crate/feature`、`--rust-no-default-features` 和 `--rust-target`。大目录可从底栏继续分批分析。 [rust-analyzer 安装](https://rust-analyzer.github.io/book/rust_analyzer_binary.html)

仅对可信项目启用 `--rust-trusted`。该模式通过本机 Cargo 和缓存依赖进行离线分析，会执行构建脚本和过程宏。 [rust-analyzer 工作区执行行为](https://rust-analyzer.github.io/book/security.html)

### SQL 与 Neo4j

点击「数据」查看读写边。在文件视图和调用路径中，若存在列关系，可通过「列血缘」查看表字段、查询结果列及其来源。SQLGlot 用于 MySQL 和 SQLite，SQL 文件可用 `-- dialect: mysql` 或 `-- dialect: sqlite` 声明方言。Neo4j 支持 `.cypher` 和可从 Python 驱动调用中提取的 Cypher。SQLAlchemy 和 Django 的常见查询可跳到模型定义。动态拼接中可推断的结果会标为候选。整个过程从源码提取证据，无需启动数据库。

</details>

## 使用方式二 · Agent 工具（MCP）

Code Graph 提供本地 stdio MCP 服务。Agent 可用它搜索目录和符号、按需分析、查询关系和读取源码证据。界面与 MCP 共用分析后端。

在 Code Graph 仓库目录安装 Agent 依赖。

```powershell
python -m pip install -r requirements-mcp.txt
```

启动独立工作台后，把以下配置加入 Harness 的 MCP 设置。用本机路径替换启动脚本。若 Harness 使用其他 Python 环境，将 `python` 替换为已安装依赖的解释器绝对路径。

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

Codex 使用以下 `config.toml` 配置。

```toml
[mcp_servers.code-graph]
command = "python"
args = ["D:/Projects/Code-Graph/codegraph_mcp.py", "--workbench", "http://127.0.0.1:8765"]
```

两种启动参数按使用场景选择。

| 参数 | 行为 |
| --- | --- |
| `--workbench http://127.0.0.1:8765` | 连接已经运行的工作台，共用当前项目和分析范围。 |
| `--project D:/Projects/my-project` | 由 Harness 启动该项目的本地后端，浏览器按需打开。用 `get_project` 返回的地址访问同一工作台。可加 `--port 8766` 固定端口。 |

**画布与对话联动**。在顶栏启用「Agent 联动」，选中节点或块，然后在对话中问「当前选中项改动会影响哪里？请在画布高亮证据」。Agent 可用 `get_canvas_selection` 读取选择，用 `show_in_workbench` 把关系和源码展示在同一个标签页。关闭联动即停止双向同步。「复制引用」和证据图链接仍可单独使用。刷新页面、切换项目或重新扫描后需重新开启联动。

关系查询的覆盖取决于当前分析范围。询问某个入口涉及哪些调用时，可以先让 Agent 分析入口文件，再查询目标函数的上下游。结果中的 `candidate` 表示推断候选。Harness 的 MCP 进程需能访问运行工作台的同一台机器。 [Code Graph Skill](skills/code-graph/SKILL.md) · [分析 API](skills/code-graph/references/api.md)

## 本次更新

- 提供独立工作台和本地 MCP 两种使用方式，Agent 可查询图谱、读取源码和打开证据图。
- 顶栏「Agent 联动」支持双向同步，Agent 可读取当前选择并在同一画布高亮分析结果。开启时显示像素扫光。
- 聚焦保留当前画布的一跳关系。可一键整理布局，并通过角标识别手动隐藏的节点和块。
- 证据图支持关系筛选，外部文件有独立样式，箭头沿目标节点边缘垂直收口。

下一步继续优化从入口到源码的导航，并扩展基于测试失败与堆栈信息的溯源分析。

[Apache-2.0 许可证](LICENSE)
