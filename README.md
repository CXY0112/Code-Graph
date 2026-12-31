# Code Graph

Code Graph 是一个本地代码蓝图，支持 Python、C++、JavaScript、TypeScript 和 Rust。打开一个陌生项目后，可以浏览模块关系、从入口沿调用下钻，并打开对应的源码和证据。

## 本次更新 · Rust

- 接入 `rust-analyzer`，按需查看 Rust 定义、调用、引用和导入，并跳转到源码。
- 支持 PyO3、Node-API 和 Rust 启动内嵌 Python 脚本。跨语言调用可在画布和 Agent API 中查看源码证据。
- 支持 Cargo feature 和目标平台。可信项目可启用离线 Cargo 分析，补齐构建脚本生成代码和过程宏的关系。
- 大型 Rust 目录显示分析覆盖情况，可分批补齐并保留已有关系。

## 后续计划

下一阶段重点优化图谱交互与 Agent Harness 适配。改进项目导航、画布钻取和源码定位，并完善 Agent API、Skill 与画布的联动，让 Harness 中的 Agent 能按需查询图谱、引用节点和回跳源码。

## 运行

需要 Python 3.12 或更新版本。在本目录安装分析依赖并打开内置示例。

```powershell
python -m pip install -r requirements.txt
python -m codegraph
```

也可以直接分析本机项目：

```powershell
python -m codegraph "D:\Projects\my-project"
```

默认打开 [本地工作台](http://127.0.0.1:8765/)。用 `--port 8766` 指定其他端口，用 `--no-browser` 仅启动服务。「打开项目」支持输入本机目录路径，也可以点击「浏览…」调用系统目录选择器。浏览需要运行工作台的环境支持 Tk 和桌面会话。

## JavaScript／TypeScript

安装 Node.js，在 Code Graph 目录运行 `npm ci`，再打开项目。工作台通过 TypeScript Compiler API 从源码快照提取定义、导入、调用和引用。支持项目内的相对导入和 `tsconfig.json` 路径别名。缺少分析依赖时仍可浏览源码文件。

「框架」关系展示 React JSX 的组件渲染、事件绑定，以及 Next.js App Router 的页面、布局和静态 `Link`。页面路由可从项目入口或搜索打开。

「请求」关系从可解析的 `fetch` 和请求封装连到 Next.js Route Handler、Python 标准库分支或已注册的 FastAPI 路由。支持可静态识别的 `basePath`、路径代理和 `include_router` 前缀。详情可跳到前端请求、后端路由、代理规则和路由挂载处。依赖运行时条件或存在多个匹配的关系在动态模式中以候选显示。

在多应用仓库中，可打开仓库根目录并用 `--frontend-scope` 限定前端扫描目录，保留仓库中的后端分析。

```powershell
python -m codegraph "D:\Projects\my-project" --frontend-scope apps/web
```

搜索页面路由并查看调用路径。增大调用深度可以继续追到请求封装和后端处理函数。启用动态分析可同时查看接口候选。

## C++ 与混合项目

将 clangd 加入 PATH，或用 `CODEGRAPH_CLANGD` 指定可执行文件。工作台读取项目根目录或 `build/` 下的 `compile_commands.json` 来解析 C++ 符号、显式调用、头文件依赖和引用。编译数据库缺失时会显示扫描提示。C++ 语义扫描目前覆盖每个工作区最多 80 个源码文件和 300 个函数。

混合项目进入同一张图谱。当前跨语言规则覆盖显式 `PYBIND11_MODULE` 中的 `m.def("名称", &函数)` 绑定和 Python 的定名导入。选中调用方时，详情可以打开 Python 调用点、C++ 绑定点和目标定义。

仓库提供 [Python/C++ 样例](examples/python_cpp/)。安装 CMake、Ninja 与 pybind11 后，可为该样例生成编译数据库。

```powershell
python -m pip install pybind11
cmake -S examples/python_cpp -B examples/python_cpp/build -G Ninja "-Dpybind11_DIR=$(python -m pybind11 --cmakedir)"
python -m codegraph examples/python_cpp
```

## Rust

将 `rust-analyzer` 加入 PATH，或用 `CODEGRAPH_RUST_ANALYZER` 指定可执行文件。`.rs` 文件进入全仓目录，展开文件或子目录后，工作台读取本地 `Cargo.toml` 生成项目信息，按需索引 Rust 定义、调用、引用与导入。可解析的一跳目标也会补到当前图谱。

默认轻量分析读取本地 Cargo 工作区成员与路径依赖，支持 `--rust-feature crate/feature`、`--rust-no-default-features` 和 `--rust-target`。展开大目录时，底栏区分已分析、待分析与不完整的 Rust 文件。点击「继续分析 Rust」会补齐下一批文件、函数或导入位置，并保留已经找到的关系。 [rust-analyzer 安装](https://rust-analyzer.github.io/book/rust_analyzer_binary.html)

需要用到外部依赖、构建脚本生成代码或过程宏时，可对可信项目启动 `python -m codegraph <项目路径> --rust-trusted`。该模式只对启动时指定的项目生效，需要可用的 Cargo、工具链和本地依赖缓存，会运行离线 Cargo 检查、构建脚本和过程宏。图谱展示项目内的位置信息。 [rust-analyzer 工作区执行行为](https://rust-analyzer.github.io/book/security.html)

Rust 中可静态定位的 `python3 -c` 内嵌脚本作为独立节点显示，详情可跳到 Rust 子进程调用点和 Python 脚本位置。Agent API 返回同一组证据。

Python 可沿 PyO3 的显式函数导出定位注册点和实现，支持导出重命名和 Maturin 的混合包路径。JS/TS 可沿静态可定位的 Node-API 模块加载定位 napi-rs 的导出函数、构造函数和显式方法。画布提供「绑定点」和「Rust 实现」跳转，Agent API 返回调用、绑定与实现三处证据。

## SQL 与 Neo4j

勾选画布顶部的「数据」，可查看查询节点与数据表、视图、Neo4j 标签和关系类型之间的读写边。在后端函数的详情中可以打开查询执行点和查询源码，也可以通过 Agent API 查询同一组关系和证据。分析只读取源码，无需启动数据库。

- MySQL 和 SQLite 使用 SQLGlot 解析 `.sql` 文件及 Python 驱动中可静态提取的 SQL。SQL 文件可用 `-- dialect: mysql` 或 `-- dialect: sqlite` 显式指定方言。扫描也会参考 `mysql/` 或 `sqlite/` 目录及可识别的方言语法。
- Neo4j 支持 `.cypher` 文件与 Python 驱动中可静态提取的 Cypher。首版识别 `MATCH`、`CREATE`、`MERGE` 以及可追到已绑定变量的写入。
- Python 调用覆盖 `sqlite3`、`pymysql`、`mysql.connector`、`MySQLdb`、`aiomysql` 和 `neo4j`。字面量查询、局部查询变量和可定位的查询文件可保留调用点与源码位置。
- 文件视图和调用路径可开启「列血缘」，查看查询结果或目标列来自哪些源列。常见 `SELECT`、CTE、`INSERT SELECT`、建表或视图查询和单表 `UPDATE` 均可追踪。可用的表结构用于展开 `*`，归属不明确的列会省略。
- SQLAlchemy 和 Django 的常用查询可跳到模型定义，识别字段映射后的实际列名。跨表 ORM 关联、自定义管理器和运行时生成的模型需要更多上下文。
- Python 的字符串拼接、f-string、`.format()`、常见 `%` 格式化及有限字符串分支可静态分析。完整常量归入静态结果，含运行时值或分支的结果在「动态分析」中显示为候选。无法确定的表名保持待确认。

## 试用路径

1. 在「总览图」辨认根目录中的 `main.py`、`routing`、`orders` 等文件和文件夹节点。
2. 选中 `orders` 并展开，进入「子目录图」。当前目录的 Python 文件以块显示，函数是块内的节点，子文件夹是单独的节点。紫色的外部文件夹块只包含直接关联的文件。
3. 选中 `service.py` 并展开，进入「文件视图」。当前文件的函数直接显示在画布上，其他文件的关联函数放在紫色文件块中。
4. 在详情里查看函数签名和上下游。点击「调用点」核对源码，也可以从 `create_order` 打开「调用路径」，继续追到 `calculate_total` 和 `volume_discount`。

单击节点可查看详情，并高亮直接相连的边和节点。拖动块标题可移动整块，块内节点也可在块中调整位置。左侧工具栏提供展开、返回和「聚焦当前节点」，悬停或键盘聚焦时可查看说明。聚焦会按当前关系筛选保留连通范围，退出后恢复完整视图和缩放。

单击画布空白处可取消选中。双击文件或文件夹可直接进入对应的文件视图或子目录图。顶部筛选默认勾选调用、导入、请求和框架。

选中节点或块后点左侧「隐藏」，可暂时收起该内容和相关连线。勾选画布顶部的「隐藏」可重新查看，并在选中后单独取消隐藏。「刷新蓝图」会清除所有隐藏标记。

悬停画布左下角的「图例」可查看边的类型和方向。悬停「缩略图」可预览节点和块，点击固定，再点收起。蓝框标出主画布当前可见区域。

画布上，调用边和导入边的箭头都指向使用者。调用实线从被调用方指向调用者，导入虚线从被导入文件指向写有导入语句的文件。

数据用圆形标记区分，读写方向为「写入方 → 数据 → 读取方」。点击数据可查看定义、读写位置和数据路径。首版识别 Python 共享变量、常量、字面量容器字段和字面量路径的 `open(...)` 访问模式。

顶部可收起项目结构。拖动图谱右侧的分隔栏调整详情宽度，分隔栏获得焦点后也可用左右方向键调整。

中键拖动或按住左键拖动空白处可平移，滚轮与 Ctrl + 滚轮都以指针为中心缩放。点击右下角的「适应」查看整张图。画布获得焦点后也可用方向键平移、`+` / `-` 缩放、`0` 回到全图。

## 分析范围

- Python 调用分析默认使用 PyCG 1.0.0，内置 AST 分析器提供文件、定义、导入和直接调用证据。项目源码按只读方式解析，工作台仅监听本机回环地址。PyCG 缺失或运行失败时，工作台用内置分析器打开项目，并在扫描结果说明原因。
- 打开或刷新项目时生成调用结果。默认显示静态关系，点击刷新旁的「静态分析」切到动态模式，琥珀色虚线显示推断出的调用候选。切换会复用当前图谱的分析结果。
- 入口线索来自 `pyproject.toml` 中的 `project.scripts`、`__main__.py` 和 `if __name__ == "__main__"`。依赖框架注册的入口可以通过搜索查找。
- 运行时派发、任意实例方法、反射、推导式与 lambda 内的调用覆盖有限。图中的调用边适合辅助源码阅读，详情保留未解析或外部调用的线索。
- 打开项目先建立受支持源码的目录索引。左侧可以搜索全仓的目录和文件名，也可搜索当前已分析范围内的符号。
- 展开子目录、文件或调用路径时，工作台分析当前范围和可定位的局部依赖。画布底部显示覆盖范围，切回近期查看过的范围可复用缓存。调用与导入关系可能随范围变化。
- 文件大小和读取预算应用于一次局部分析。超过单文件 512 KB 或当前分析预算的文件仍可在目录中找到。刷新蓝图会重新建目录索引并清除缓存。

## Agent 分析与节点引用

在右侧详情栏点击「复制引用」，将节点引用粘贴给本机的 agent。Agent 可用本地 `/api/v1/` 接口搜索符号、查询调用关系和读取调用点。诊断中附上接口返回的 `open` 链接，可以回到画布及对应的源码行。工作台需保持运行并打开对应项目。 [Code Graph Skill](skills/code-graph/SKILL.md) · [分析 API](skills/code-graph/references/api.md)

## 可选 JARVIS 精查

安装试验版本后，动态模式下聚焦 Python 函数、数据或文件会在后台分析相关函数。每次最多 10 个入口，总预算为未缓存入口数乘以 2.5 秒。同一文件的入口会合批分析。超过 2 个未缓存入口时，画布会提示等待时间可能较长。精查使用静态推断，详情标出 JARVIS 证据和分析状态。 [试验版本源码](https://github.com/nuanced-dev/jarviscg/tree/c56c9d4c0a9ef23417934e710eb45b6b7ff19377)

```powershell
python -m pip install "jarviscg @ git+https://github.com/nuanced-dev/jarviscg.git@c56c9d4c0a9ef23417934e710eb45b6b7ff19377"
```

也可以用 `CODEGRAPH_JARVIS_SOURCE` 指向该版本源码的 `src` 目录。设置后重启工作台。
