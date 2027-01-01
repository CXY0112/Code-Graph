# Code Graph 分析 API v1

接口通过本机工作台的 `/api/v1/` 提供，响应为 UTF-8 JSON。例如 `GET http://127.0.0.1:8765/api/v1/project` 返回当前项目。其余查询建议带上 `project` 和 `revision`，这两个值分别来自响应的 `project.id` 和 `project.revision`。打开其他项目或刷新图谱后，携带旧版本的查询会收到 HTTP 409。

| GET 路径 | 参数与结果 |
| --- | --- |
| `project` | 项目标识、版本、每种语言的分析器能力、摘要与入口引用 |
| `search` | `q` 为搜索词，可指定 `kind` 为 `folder`、`file`、`class`、`function`、`type`、`variable`、`data`、`query`、`route` 或 `script`。`language` 可取 `python`、`cpp`、`javascript`、`typescript`、`rust`、`sql` 或 `cypher`。可用 `role` 查 `component`、`page`、`layout`、`handler` 或 `route`。`limit` 默认 20，上限 100。结果包含节点和引用。 |
| `node` | `id` 为节点标识。返回定义、引用、直接子节点和未解析线索。`limit` 限制子节点和未解析线索各自的数量，默认 20，上限 100。`offset` 为子节点列表的起始序号，从 1 开始。 |
| `relations` | `id` 为节点标识。`direction` 可取 `dependencies`、`dependents`、`both`，默认 `both`。`kind` 可取 `all`、`call`、`import`、`reference`、`request`、`read`、`write`、`route`、`render`、`event`、`column-read`、`column-write` 或 `lineage`。可用 `analyzer` 限定来源。`depth` 默认 1，上限 5。`limit` 默认 40，上限 200。 |
| `source` | `id` 为节点标识，`line` 可指定源码行，默认从定义开始。返回源码窗口、行号范围和链接。 |
| `metadata` | `id` 为节点标识。返回最后修改时间 `modifiedAt`，采用 Unix 毫秒时间戳。 |
| `dispatch` | `id` 为 Python 函数节点标识。返回该函数一跳范围内的调用候选。`limit` 默认 40，上限 200。 |
| `candidates` | 当前版本的候选调用，可按 `offset` 分页，序号从 1 开始。`limit` 默认 500，上限 2,000。返回 `total` 和候选边。 |
| `precision` | 必须提供 `id`、`project` 和 `revision`，返回某节点的 JARVIS 精查进度、入口清单和预算。 |
| `resolve` | 传入引用中的 `project`、`revision`、`id`、`kind`、`qualified` 及已有的 `path`、`line`。刷新后按文件、类型和限定名定位唯一的当前定义，并返回新引用。 |
| `ui/evidence` | 接受同一节点引用和可选的 `direction`、`relation`、`depth`。返回画布所需的节点引用与关系摘要，最多 16 条关系。`relation` 使用 `relations` 的关系类型枚举。 |
| `ui/selection` | 提供当前 `project` 和可选的画布标识 `view`。返回 `selected`（当前选择及其引用）、`empty`（未选中）、`disconnected`（联动未开启或已结束）或 `multiple`（存在多个联动画布，可用对应的 `view` 再查询）。 |

按需工作台的响应带有 `scope`。`catalogFiles` 是全仓目录覆盖，`indexedFiles` 是当前分析快照中的文件数。需要分析另一个范围时，向 `/api/v1/analyze` 发送同源 JSON `POST`，传入 `project`、`scope.generation` 对应的 `generation`、目标目录或节点 `id`，以及可选的 `depth`（1–5，默认 2）。响应默认返回更新后的图谱。传入 `summary: true` 时，仅返回同一版本的项目摘要。后续查询使用返回的 `project.revision`。重新扫描项目会生成新的 `generation`。未纳入当前范围的文件仍可用 `search` 和 `source` 查找路径与源码。

`dependencies` 沿图谱箭头向上游查，`dependents` 向下游查。调用和导入从被使用者指向使用者。数据边按「写入方 → 数据 → 读取方」返回，数据节点提供 `subtype`、`namespace` 和定位信息。`evidence.node` 是实际证据所在的节点，可用它和 `evidence.start` 调用 `source`，或打开 `evidence.open` 在画布核对。证据可带起止列，按从 0 开始的 UTF-8 字节偏移记录。`status` 为 `resolved` 或 `candidate`，`analyzer` 记录关系来源，`truncated` 表示查询达到了返回上限。

通过同源 `POST /api/v1/precision` 启动精查，JSON 提供 `id`、`project` 和 `revision`，请求头 `Origin` 使用当前工作台地址。精查支持文件、函数和数据节点。用 GET 查询状态，结束后从 `candidates` 或 `dispatch` 获取结果。`refinement` 记录 JARVIS 来源、入口和定位依据。JARVIS 输出是调用者与目标配对，调用点来自可唯一核对的源码证据。精查结果属于候选。

跨语言调用额外返回 `bridge.kind`、`bridge.export` 和 `bridge.evidence`。`evidence.open` 打开 Python 调用点，`bridge.evidence.open` 打开 C++ 绑定声明，关系中被调用节点的 `reference.open` 打开 C++ 定义。

Rust 的调用、导入和引用可用 `analyzer=rust-analyzer` 查找。Rust 启动内嵌 Python 脚本的边使用 `analyzer=python-subprocess` 和 `bridge.kind=python-subprocess`。`evidence` 定位 Rust 调用，`bridge.evidence` 定位 Python 字符串的源码范围，目标节点为 `kind=script`。

Python → Rust 的 PyO3 边使用 `analyzer=pyo3`，JS/TS → Rust 的 napi-rs 边使用 `analyzer=node-api`。顶层 `evidence` 定位调用点，`bridge.evidence` 定位导出或注册位置，`bridge.implementation` 定位 Rust 实现。`bridge.export` 提供解析到的导出名。

Rust 文件节点的 `analysisState` 可能为 `catalog`、`partial` 或 `indexed`，`analysisProgress` 提供当前文件的进度和原因。`scope.rust` 汇总 `indexed`、`partial`、`pending` 与 `canContinue`。当前视图可继续时，以 `POST /api/v1/analyze` 提交同一个 `id`、`depth`、`project`、`generation`，同时传入当前 `revision` 和 `nextBatch: true`。下一批结果合并到当前图谱，响应返回新版本。过期版本返回 HTTP 409。

框架边使用 `route`、`render` 和 `event`。通过 `search?kind=route` 定位 Next.js 页面路由，再逐跳查询页面、布局、JSX 组件或事件处理函数。

HTTP 请求边沿依赖方向从后端处理方指向前端请求方。用 `kind=request` 查询。`evidence` 指向前端请求点，`route.method` 和 `route.path` 是匹配依据，`route.evidence` 指向 Next.js 或 Python 路由。经封装匹配时，`transport` 提供封装里的 `fetch` 证据。可用时，`routing[]` 提供 Next.js 代理规则和 FastAPI 挂载证据。未确定的运行时分支和多个匹配保留为 `candidate`。

「复制引用」生成的 JSON 可直接作为 agent 上下文，`reference.open` 是返回画布的链接。图谱刷新后，旧引用可以重新定位到定义。此前的调用行应使用新图谱重新查询，再附上更新后的证据链接。

MCP 的 `show_in_workbench` 返回两种链接。`open` 使用 `#evidence?`，打开带关系高亮和源码的证据图。`sourceOpen` 指向单个源码位置。证据图链接可在 Harness 的浏览器面板或本机外部浏览器打开。

查询执行关系通过 `kind=call` 返回。`evidence` 指向调用点，`query.dialect` 记录 SQL 方言或 Cypher，`query.evidence` 指向查询语句。对查询或资源节点使用 `kind=read` 或 `kind=write` 可检查表、视图、Neo4j 标签和关系类型的读写证据。资源节点的 `namespace` 可区分作用域不同的同名资源。

ORM 执行边还提供 `query.orm` 和 `query.model`，后者可跳到模型定义。`kind=column-read` 和 `kind=column-write` 查询列访问。`kind=lineage` 从来源列指向结果列或目标列。对查询节点使用 `kind=lineage`，可直接获得该查询建立的列血缘。动态拼接 SQL 的执行与数据关系沿用 `status=candidate`，核对源码后再用于诊断。
