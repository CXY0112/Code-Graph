# 代码蓝图 / Code Graph 设计方案（V1 修订版）

## 1. 项目定位

**一句话定位**：Code Graph 是一个面向 vibe coding 的**只读代码结构蓝图工具**。它把项目/模型代码提取成多粒度、可折叠的拓扑图，让开发者先看结构、再下钻细节，从而更准确地定位问题、描述需求、指挥 agent 修改代码。

**核心价值**：

- 不是画图玩具，而是 **agent 指挥台的“结构视图”**；
- 开发者通过蓝图快速建立代码心智模型，减少“靠 chat 猜代码”的盲区；
- 选中节点/子图后，可生成结构化上下文和指令草稿，发给 agent；
- 图构建完全由静态分析完成，**LLM 不参与图提取**；LLM 只用于解释和指令生成建议；
- V1 **只读**：不修改代码、不做 git 管理、不做 diff。

---

## 2. V1 目标与非目标

### 目标

1. **通用软件蓝图**：按项目树、文件组织、类/函数嵌套、调用关系、签名级数据流生成层级图。
2. **模型算法蓝图**：按模型模块树 → 子模块 → 算子拓扑展示结构，边表示张量/数据依赖。
3. **多粒度折叠**：默认模块级，按需展开到函数/算子级。
4. **只读审阅**：支持搜索、过滤、聚焦、选中节点查看签名与上下游。
5. **指挥 agent**：选中节点/子图，生成“结构上下文包”和指令草稿，用户确认后发给 agent。
6. **确定性图**：同一份代码重复生成结果一致，可手动刷新。

### 非目标（V1 明确不做）

- 不做 git 集成、commit/PR 审阅、diff 高亮；
- 不做自动改代码、自动重构；
- 不做全程序精确数据流分析；
- 不让 LLM 生成或修改图结构；
- 不承诺“图乱=设计差”，只提供可解释结构指标作为辅助信号；
- 不替代 IDE、调试器、Netron。

---

## 3. 核心工作流：看蓝图 → 选节点 → 指挥 agent

1. 打开项目或模型代码，生成模块级蓝图。
2. 开发者浏览模块依赖、调用关系、函数签名、输入输出。
3. 发现可疑模块/函数/子图，点击展开到下钻层级。
4. 选中节点或子图，查看：
   - 代码位置、签名、参数/返回值；
   - 调用者、被调用者；
   - 相关数据边；
   - 所在模块和层级。
5. 点击“生成 agent 上下文”：
   - 自动序列化选中子图的结构信息；
   - 生成一段可编辑的指令草稿，例如“请修改 `order_service.create_order`，它被 `api` 和 `batch_job` 调用，输入输出如下……注意不要破坏 `validate_user` 的调用约定”。
6. 用户确认/编辑后发给 agent。
7. agent 修改代码后，用户手动刷新蓝图，继续审阅。

V1 不自动对比前后图，但支持“重新生成图”作为人工复核手段。

---

## 4. 统一图模型

两类场景共用一套多粒度可折叠图 schema：

```json
{
  "nodes": [
    {
      "id": "func:app/service/order.py:create_order",
      "level": "function",
      "kind": "file|class|function|nested_function|model_module|operator",
      "name": "create_order",
      "code_location": {"file": "app/service/order.py", "line": 12},
      "signature": "create_order(user_id: int) -> Order",
      "metadata": {"dtype": "...", "shape": "..."}
    }
  ],
  "edges": [
    {
      "source": "func:create_order",
      "target": "func:validate_user",
      "kind": "call|data|contains|import|tensor|control",
      "payload": {"arg": "user_id", "return": "Order"}
    }
  ]
}
```

- **节点层级**：项目 → 目录 → 文件/模块 → 类 → 函数 → 嵌套函数；模型场景为模型 → 大模块 → 子模块 → 算子。
- **边类型**：`contains`、`call`、`data`、`import`、`tensor`、`control`。
- **折叠**：折叠父节点时内部边聚合为父节点间边，带计数；展开恢复细节。

---

## 5. 系统架构

```text
源码/模型文件
   ↓
解析层：Python ast / tree-sitter / torch.fx / ONNX parser
   ↓
符号与作用域解析：模块、类、函数、嵌套、import 别名
   ↓
关系提取：包含关系、调用边、签名级数据边、模型张量边
   ↓
图构建与聚合：NetworkX 内存图 → 折叠/过滤 → JSON
   ↓
前端蓝图视图：分层布局、折叠展开、搜索、选中、指标面板
   ↓
Agent 上下文层：选中子图序列化 → 指令草稿 → 用户确认 → 发给 agent
```

LLM 不参与解析、符号解析、调用解析和图构建；只出现在“解释选中节点”和“生成指令草稿”两步。

---

## 6. 通用软件提取管线（V1）

1. **解析**：Python 用 `ast`；多语言后续用 `tree-sitter`。
2. **符号表**：模块、类、函数、嵌套函数、参数、局部变量、import 别名。
3. **调用图**：解析直接调用、方法调用、跨文件调用；解析不了的目标标 `dynamic/unknown`，不强行猜。
4. **签名级数据流**：
   - 实参 → 形参；
   - 返回值 → 调用点接收变量；
   - 局部赋值链可选；
   - 跨函数默认只到参数/返回值粒度。
5. **层级组织**：文件系统目录 + AST 嵌套关系形成 `contains` 边。
6. **过滤**：默认隐藏标准库/第三方库内部节点，只保留“调用了某 API”的边。

---

## 7. 模型算法提取管线（V1）

- PyTorch：`torch.fx` / `torch.export` 提取算子图；`nn.Module` 树提供模块层级。
- ONNX：解析节点和张量边，保留 shape/dtype。
- 展示：高层为 `Backbone → Neck → Head` 或模块树；展开后看子模块内部算子拓扑；边标注张量 shape/dtype。
- V1 不做优化前后/量化前后差异对比，后续扩展。

---

## 8. 蓝图视图与交互

**默认视图**：模块级依赖图，隐藏标准库和第三方内部节点。

**交互**：

- 点击模块展开到类/函数级；
- 点击函数查看签名、调用者、被调用者、输入输出；
- 搜索节点/函数名；
- 按边类型开关：调用、数据、包含、import、张量；
- 按调用深度展开 1~2 跳邻域；
- 异常高亮：`unknown` 调用、循环依赖、孤立节点、高扇出节点；
- 结构指标面板：扇入扇出、循环依赖、跨模块边数、内聚/耦合启发式指标，点击可定位节点。

**噪声控制**：

- 默认模块级，不全图展开；
- 折叠聚合边；
- 过滤标准库/第三方；
- 区分“提取噪声”（动态调用、粒度过细）和“设计信号”（循环依赖、跨层调用、高扇出）。

---

## 9. 指挥 agent 的上下文包设计

选中节点/子图后，生成结构化上下文：

```json
{
  "selected_nodes": [
    {
      "id": "func:create_order",
      "signature": "create_order(user_id: int) -> Order",
      "code_location": "app/service/order.py:12",
      "callers": ["api:post_order", "batch_job:run"],
      "callees": ["validate_user", "save_order"],
      "data_edges": [
        {"from": "user_id", "to": "validate_user.user_id"},
        {"from": "save_order", "to": "Order"}
      ]
    }
  ],
  "subgraph_summary": "选中子图包含 3 个函数、2 条调用边、1 条数据边",
  "structural_flags": ["high_fan_in", "cross_module_call"]
}
```

然后生成**可编辑的指令草稿**，例如：

> 请修改 `app/service/order.py` 中的 `create_order`。它当前被 `api.post_order` 和 `batch_job.run` 调用，内部调用 `validate_user` 和 `save_order`。输入 `user_id: int`，返回 `Order`。请保持 `validate_user` 的调用约定不变，并注意该函数扇入较高，改动需兼容两个调用方。

用户确认后再发给 agent。V1 不自动把 agent 输出写回图；用户改完代码后手动刷新蓝图。

---

## 10. V1 MVP 范围

**先做 Python 通用软件蓝图**：

- `ast` 解析项目，生成项目/目录/文件/类/函数/嵌套层级；
- 符号表 + import 解析，生成直接调用边；
- 签名级数据边；
- 前端模块级折叠图，支持展开、搜索、过滤、选中；
- 基础结构指标：扇入扇出、循环依赖、跨模块边数；
- 选中节点/子图 → 生成 agent 上下文包和指令草稿；
- 图 JSON 可复现，支持手动刷新。

**模型蓝图作为并行/第二阶段**：

- PyTorch `torch.fx` / ONNX 解析；
- 模块树 + 算子拓扑；
- 张量边标注 shape/dtype；
- 同样支持选中子图 → 指挥 agent。

V1 不做 git、diff、自动改代码、运行时 trace。

---

## 11. 技术选型

- 解析：Python `ast`、`symtable`、Jedi/PyCG 思路；多语言后续 `tree-sitter`。
- 图：`NetworkX` 做内存分析与环检测，导出 JSON。
- 前端：`React Flow` / `Cytoscape.js`，分层布局 + 模块分区 + 边聚合。
- 模型：`torch.fx` / `torch.export`、ONNX parser。
- Agent 联动：上下文序列化 + 指令草稿；LLM 只做解释/草稿建议，不写回图。

---

## 12. 风险与边界

- 动态语言静态分析有上限：`getattr`、反射、回调、多态会漏，标 `dynamic/unknown`。
- 全图必然嘈杂：默认模块级 + 按需展开 + 过滤。
- 布局算法影响观感：指标与视觉噪声分离，避免误判设计。
- LLM 上下文要控制大小：只带选中子图和必要边。
- V1 只读：不承诺自动修改、不做 diff，避免范围膨胀。

---

## 13. 验收标准（V1）

在一个真实 Python 项目或 PyTorch 模型代码中，开发者能否：

1. 打开项目后默认看到模块级蓝图，而不是毛线图；
2. 点进某个模块，看到函数签名、调用者、被调用者、输入输出；
3. 选中一个函数/子图，生成结构上下文和指令草稿，发给 agent；
4. 看到循环依赖、高扇出、跨模块调用等可解释信号；
5. 改完代码后手动刷新蓝图，图结构正确更新；
6. 同一份代码重复生成图结果一致。

Code Graph 的 V1 定位：**它不是画图工具，也不是改代码工具，而是 vibe coding 时代“看蓝图、指挥 agent”的只读结构审阅台。**