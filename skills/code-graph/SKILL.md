---
name: code-graph
description: 查询正在运行的本地 Code Graph 工作台，根据节点引用梳理模块和调用关系、诊断代码问题或分析改动的影响，并返回能跳到源码的证据链接。适用于用户提供 Code Graph 引用或明确要求用 Code Graph 分析的任务。
---

# Code Graph

使用用户提供的节点引用中的 `api` 地址。若用户只指定工作台，先查询 `/api/v1/project` 确认当前项目。工作台须运行在本机回环地址。

1. 用 `resolve` 核对复制的引用，或用 `search` 在指定项目中定位符号。后续查询使用返回的项目 ID、图谱版本和节点 ID。
   如果 `scope` 表明目标文件尚未进入当前分析范围，先调用 `POST /api/v1/analyze` 分析该范围，再用新图谱版本查询关系。
2. 用 `relations` 查上下游，按实际问题限定方向和跳数。追踪数据时按 `read`、`write` 查询，并打开 `evidence` 核对读写点。追踪前端时从 `kind=route` 的页面节点开始，沿 `route`、`render`、`event` 和 `call` 定位请求方，再用 `request`、`routing` 和 `route.evidence` 核对代理和后端路由。调用或请求中的 `candidate` 表述为候选。
3. 从后端继续追踪数据库时，沿 `call` 找到 `kind=query` 的节点，用 `query.evidence.open` 核对查询源码。ORM 查询可通过 `query.model.open` 核对模型映射。沿 `read`、`write` 追踪资源，或用 `lineage` 查询来源列与目标列。遇到同名资源时核对 `namespace` 和 `dialect`。动态拼接查询沿用 `candidate` 状态。
4. 返回诊断和证据。优先引用关系中的 `evidence.open` 链接来定位调用点，引用节点的 `reference.open` 链接来定位定义。对于图谱刷新后无法解析的引用，按限定的项目、文件和限定名重新搜索。

接口参数、方向和链接格式见 [分析 API](references/api.md)。
