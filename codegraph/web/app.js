import { Canvas, COLUMN_DISPLAY, Minimap, element, kindIcon, uiIcon } from "./graph.js";
import { ROOT, hierarchy, overview, directory, fileView, evidenceFilter, evidenceView, focusedChart, hiddenContents, edgeIsVisible, omitHidden,
  dependencies, fileMember, frontendNode } from "./views.js";

const $ = (id) => document.getElementById(id);
const edgeControls = ["calls", "imports", "data", "columns", "references", "requests", "framework"]
  .map((name) => [name, $(`show-${name}`)]);
const normalEdgeFilters = Object.fromEntries(edgeControls.map(([name, input]) => [name, input.checked]));
const state = {
  graph: null, nodes: new Map(), children: new Map(), incoming: new Map(), outgoing: new Map(),
  expanded: new Set(), selected: "", view: { mode: "overview", anchor: "" }, history: [],
  visible: new Set(), hiddenMarks: new Set(), hiddenContents: new Set(),
  tab: "detail", sourceStart: null, dynamic: false, candidates: null,
};
const minimap = new Minimap($("minimap-control"), $("minimap-toggle"), $("minimap-panel"));
document.addEventListener("codegraph:theme", () => {
  minimap.dirty = true;
  minimap.schedule();
});
const canvas = new Canvas($("viewport"), $("stage"), {
  onSelect: selectNode, onExpand: expandSelection, zoomLevel: $("zoom-level"), minimap,
});
let sourceToken = 0;
let noticeTimer = 0;
let openDialogVersion = 0;
let pendingScope = null;
let scopeTask = null;
let scopeBusy = null;
let agentConnection = null;

function plural(count, suffix) { return `${count} ${suffix}`; }

function action(text, onClick, className = "button") {
  const button = element("button", className, text);
  button.type = "button";
  button.addEventListener("click", onClick);
  return button;
}

function appendTo(map, key, value) {
  if (!map.has(key)) map.set(key, []);
  map.get(key).push(value);
}

function allowed(item) {
  return state.dynamic || !item.dynamic;
}

function ingest(graph, keepSelection = false, scopeUpdate = false) {
  const previous = keepSelection && !scopeUpdate ? state.nodes.get(state.selected) : null;
  state.graph = graph;
  state.candidates = null;
  state.candidateRequest = null;
  state.refinements = new Map();
  if (!scopeUpdate) {
    if (agentConnection) stopAgentLink();
    pendingScope = null;
    state.hiddenMarks.clear();
    $("show-hidden").checked = false;
    state.history = [];
    canvas.layouts.clear();
  }
  $("precision-notice").hidden = true;
  state.index = hierarchy(graph);
  state.nodes = state.index.nodes;
  state.children = state.index.children;
  state.incoming = new Map();
  state.outgoing = new Map();
  state.references = new Map();
  state.usedReferences = new Map();
  state.requests = new Map();
  state.framework = new Map();
  state.dataRelations = new Map();
  state.columnRelations = new Map();
  for (const edge of graph.calls) {
    appendTo(state.outgoing, edge.source, edge);
    appendTo(state.incoming, edge.target, edge);
  }
  for (const edge of graph.references || []) {
    appendTo(state.references, edge.target, edge);
    appendTo(state.usedReferences, edge.source, edge);
  }
  for (const edge of graph.requests || []) {
    appendTo(state.requests, edge.source, edge);
    appendTo(state.requests, edge.target, edge);
  }
  for (const edge of graph.framework || []) {
    appendTo(state.framework, edge.source, edge);
    appendTo(state.framework, edge.target, edge);
  }
  for (const edge of graph.dataRelations || []) {
    appendTo(state.dataRelations, edge.source, edge);
    appendTo(state.dataRelations, edge.target, edge);
  }
  for (const edge of graph.columnRelations || []) {
    appendTo(state.columnRelations, edge.source, edge);
    appendTo(state.columnRelations, edge.target, edge);
  }
  const labels = { python: "Python", cpp: "C++", rust: "Rust", javascript: "JS", typescript: "TS", sql: "SQL", cypher: "Cypher" };
  const languages = [...new Set(graph.analyzers.map((item) => labels[item.language] || item.language))];
  $("sidebar-tagline").title = graph.scope && !graph.scope.indexedFiles ? "已建立源码目录" : `本地 ${languages.join(" / ")} 分析`;
  $("show-references").closest("label").hidden = !graph.references?.length;
  $("show-requests").closest("label").hidden = !graph.requests?.length;
  $("show-framework").closest("label").hidden = !graph.framework?.length;
  $("legend-reference").hidden = !graph.references?.length;
  $("legend-request").hidden = !graph.requests?.length;
  $("legend-framework").hidden = !graph.framework?.length;
  $("legend-lineage").hidden = !graph.columnRelations?.some((edge) => edge.kind === "lineage");
  if (!keepSelection) {
    state.selected = "";
    state.expanded.clear();
    $("search").value = "";
  }
  if (!scopeUpdate && state.view.mode === "agent") {
    state.view = { mode: "overview", anchor: "" };
  } else if (state.view.anchor && !state.nodes.has(state.view.anchor) && state.nodes.has(state.view.file)) {
    state.view = { mode: "file", anchor: state.view.file, file: state.view.file };
  } else if (!keepSelection || (state.view.anchor && !state.nodes.has(state.view.anchor))) {
    state.view = { mode: "overview", anchor: "" };
  } else if (!scopeUpdate) {
    state.view = { mode: state.view.mode, anchor: state.view.anchor };
  }
  if (previous?.path) {
    const matches = graph.nodes.filter((node) => node.path === previous.path
      && node.kind === previous.kind && node.qualified === previous.qualified);
    state.selected = matches.length === 1 ? matches[0].id : state.nodes.has(previous.id) ? previous.id : "";
    let parent = state.nodes.get(state.selected)?.parent;
    while (parent) {
      state.expanded.add(parent);
      parent = state.nodes.get(parent)?.parent;
    }
    state.sourceStart = null;
  }
  if (!state.nodes.has(state.selected)) {
    state.selected = "";
    state.tab = "detail";
  }
  const actual = graph.path.split(/[\\/]/).filter(Boolean);
  $("project-name").textContent = graph.name || actual.at(-1);
  $("project-name").title = graph.path;
  document.title = `${graph.name} · Code Graph`;
  $("workspace").setAttribute("aria-busy", "false");
  render(!scopeUpdate);
  updateScopeStatus();
  if (state.dynamic) loadCandidates();
}

function updateScopeStatus() {
  const scope = state.graph?.scope;
  const status = $("scope-status");
  const more = $("scope-more");
  status.hidden = !scope;
  more.hidden = true;
  if (!scope) return;
  if (scopeBusy?.generation === scope.generation) {
    status.textContent = "正在分析当前范围…";
  } else if (scope.anchor && scope.anchor === viewScopeAnchor()) {
    const details = `当前范围 ${scope.scopeIndexed}/${scope.scopeFiles} 个文件`;
    if (scope.rust) {
      const { indexed, partial, pending, profile, canContinue } = scope.rust;
      const mode = profile.mode === "cargo" ? "Cargo" : profile.mode === "lightweight" ? "轻量" : "";
      status.textContent = [details, `Rust${mode ? `（${mode}）` : ""} 已分析 ${indexed}`,
        partial ? `不完整 ${partial}` : "", pending ? `待分析 ${pending}` : ""].filter(Boolean).join(" · ");
      more.hidden = !canContinue;
    } else if (scope.scopeSkipped) status.textContent = `${details} · ${scope.scopeSkipped} 个文件未纳入分析`;
    else if (scope.scopeIndexed < scope.scopeFiles) status.textContent = `${details} · 展开子目录可继续分析`;
    else status.textContent = details;
  } else {
    status.textContent = scope.indexedFiles ? `目录 ${scope.catalogFiles} 个文件 · 当前已分析 ${scope.indexedFiles} 个`
      : `目录 ${scope.catalogFiles} 个文件 · 展开后开始分析`;
  }
}

function viewScopeAnchor() {
  const { mode, anchor, file } = state.view;
  if (!anchor || mode === "overview" || mode === "agent" || anchor === ROOT) return "";
  if (mode === "directory") return anchor;
  const fileId = state.nodes.get(anchor)?.file || file || "";
  return state.nodes.get(fileId)?.generated ? "" : fileId;
}

function requestScope(id = viewScopeAnchor(), nextBatch = false) {
  const graph = state.graph;
  if (!id || !graph?.scope) {
    pendingScope = null;
    updateScopeStatus();
    return Promise.resolve();
  }
  const depth = state.view.mode === "trace" ? Number($("depth").value) : 2;
  if (!nextBatch && !scopeTask && graph.scope.anchor === id && graph.scope.depth === depth) {
    updateScopeStatus();
    return Promise.resolve();
  }
  pendingScope = { id, depth, project: graph.project.id, generation: graph.scope.generation,
    ...(nextBatch ? { nextBatch, revision: graph.project.revision } : {}) };
  scopeTask ||= analyzePendingScopes();
  return scopeTask;
}

async function analyzePendingScopes() {
  while (pendingScope) {
    const request = pendingScope;
    pendingScope = null;
    scopeBusy = request;
    updateScopeStatus();
    try {
      const graph = await fetchJson("/api/v1/analyze", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
      });
      if (!pendingScope && state.graph?.scope?.generation === request.generation) {
        scopeBusy = null;
        ingest(graph, true, true);
        const focused = state.nodes.get(state.view.focus?.id);
        if (state.dynamic && focused) refineFocus(focused);
      }
    } catch (error) {
      if (!pendingScope && state.graph?.scope?.generation === request.generation) notify(error.message);
    }
  }
  scopeBusy = null;
  scopeTask = null;
  updateScopeStatus();
}

function selectNode(id) {
  const node = state.nodes.get(id);
  if (!state.graph || (id && !node) || (!id && !state.selected)) return;
  state.selected = id;
  state.tab = "detail";
  state.sourceStart = null;
  let owner = node;
  while (owner) {
    if (state.children.has(owner.id)) state.expanded.add(owner.id);
    owner = state.nodes.get(owner.parent);
  }
  renderTree();
  renderCanvasSelection();
  renderInspector();
}

function render(reset = false, camera) {
  renderTree();
  renderCanvas(reset, camera);
  renderInspector();
}

function navigate(mode, anchor = "") {
  if (!state.graph) return;
  if (state.view.mode === mode && state.view.anchor === anchor) return;
  state.history.push({ view: state.view, selected: state.selected, camera: canvas.snapshot() });
  state.view = { mode, anchor, file: state.nodes.get(anchor)?.file };
  if (anchor) state.expanded.add(anchor);
  render(true);
  requestScope();
  return state.view;
}

function goUp() {
  const previous = state.history.pop();
  if (!previous) return;
  state.view = previous.view;
  if (!state.nodes.has(state.view.anchor) && state.nodes.has(state.view.file)) {
    state.view = { mode: "file", anchor: state.view.file, file: state.view.file };
  }
  state.selected = previous.selected;
  state.tab = "detail";
  state.sourceStart = null;
  render(true, previous.camera);
  requestScope();
}

function treeRow(node, depth, searchResult = false) {
  const row = element("div", "tree-row");
  row.style.paddingLeft = `${8 + depth * 13}px`;
  row.classList.toggle("active", state.selected === node.id);
  const children = (state.children.get(node.id) || []).filter(allowed);
  const open = state.expanded.has(node.id);
  if (children.length && !searchResult) {
    const toggle = action("", () => {
      if (open) state.expanded.delete(node.id);
      else state.expanded.add(node.id);
      renderTree();
    }, "disclosure");
    toggle.append(uiIcon("caret-right"));
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", `${open ? "折叠" : "展开"} ${node.name}`);
    toggle.dataset.focus = `toggle:${node.id}`;
    row.append(toggle);
  } else {
    row.append(element("span", "disclosure"));
  }
  const button = action("", (event) => {
    selectNode(node.id);
    if (event.detail === 2) expandSelection(node.id);
  }, "tree-hit");
  button.dataset.focus = node.id;
  button.title = node.qualified || node.name;
  if (state.selected === node.id) button.setAttribute("aria-current", "true");
  button.append(kindIcon(node.kind, node.subtype), element("span", "name", searchResult ? node.qualified : node.name));
  if (node.kind === "folder") button.append(element("span", "count", node.fileCount));
  row.append(button);
  return row;
}

function renderTree() {
  const tree = $("tree");
  const refocus = tree.contains(document.activeElement) ? document.activeElement.dataset.focus : null;
  const term = $("search").value.trim().toLocaleLowerCase();
  const fragment = document.createDocumentFragment();
  if (term) {
    const matches = [...state.nodes.values()].filter((node) => node.id !== ROOT && allowed(node) &&
      [node.name, node.path, node.qualified].some((part) => part?.toLocaleLowerCase().includes(term)));
    matches.sort((a, b) => Number(b.name.toLocaleLowerCase() === term) - Number(a.name.toLocaleLowerCase() === term));
    fragment.append(element("p", "tree-caption", `搜索结果 · ${matches.length}`));
    for (const node of matches.slice(0, 100)) fragment.append(treeRow(node, 0, true));
    if (!matches.length) fragment.append(element("p", "tree-empty", "没有匹配的节点。"));
  } else {
    const folderCount = state.nodes.size - state.graph.nodes.length - 1;
    fragment.append(element("p", "tree-caption", `${folderCount} 个文件夹 · ${state.nodes.get(ROOT).fileCount} 个文件`));
    function branch(node, depth) {
      fragment.append(treeRow(node, depth));
      if (!state.expanded.has(node.id)) return;
      for (const child of (state.children.get(node.id) || []).filter(allowed)) branch(child, depth + 1);
    }
    for (const node of state.children.get(ROOT) || []) branch(node, 0);
  }
  tree.replaceChildren(fragment);
  if (refocus) [...tree.querySelectorAll("[data-focus]")].find((button) => button.dataset.focus === refocus)?.focus();
}

function traceGraph(anchor, depth, graph, filters) {
  const outgoing = new Map();
  const incoming = new Map();
  const traceEdges = dependencies(graph, { ...filters, imports: false })
    .flatMap(([kind, sites]) => sites.map((edge) => ({ ...edge, kind })));
  for (const edge of [...traceEdges, ...(filters.data ? graph.dataRelations || [] : []),
    ...(filters.columns ? graph.columnRelations || [] : [])]) {
    appendTo(outgoing, edge.source, edge);
    appendTo(incoming, edge.target, edge);
  }
  const ranks = new Map([[anchor, 0]]);
  const parents = new Map();
  function traverse(direction, sign) {
    let frontier = [anchor];
    const visited = new Set(frontier);
    for (let hop = 1; hop <= depth; hop += 1) {
      const next = [];
      for (const id of frontier) {
        for (const edge of direction.get(id) || []) {
          const neighbor = sign === 1 ? edge.target : edge.source;
          if (visited.has(neighbor)) continue;
          visited.add(neighbor);
          next.push(neighbor);
          if (sign === 1) parents.set(neighbor, id);
          if (!ranks.has(neighbor)) ranks.set(neighbor, hop * sign);
        }
      }
      frontier = next;
    }
  }
  traverse(outgoing, 1);
  traverse(incoming, -1);
  const limit = 50;
  const chosen = new Set([anchor]);
  if (ranks.size > limit && filters.requests) {
    // Preserve complete request trails ahead of unrelated siblings in dense page graphs.
    const paths = [anchor, ...parents.keys()].flatMap((id) =>
      ranks.get(id) < depth ? (outgoing.get(id) || []).filter((edge) => edge.kind === "requests") : []);
    paths.sort((a, b) => Number(a.dynamic) - Number(b.dynamic) || ranks.get(a.source) - ranks.get(b.source));
    for (const edge of paths) {
      const trail = [edge.target];
      for (let id = edge.source; id !== undefined && id !== anchor; id = parents.get(id)) trail.push(id);
      if (chosen.size + trail.filter((id) => !chosen.has(id)).length > limit) continue;
      for (const id of trail) chosen.add(id);
    }
  }
  const ordered = [...ranks].sort(([, a], [, b]) => Math.abs(a) - Math.abs(b));
  for (const [id] of ordered) {
    if (chosen.size === limit) break;
    chosen.add(id);
  }
  const nodes = [...chosen].map((id) => state.nodes.get(id));
  const edges = new Map();
  for (const id of chosen) {
    for (const edge of outgoing.get(id) || []) {
      if (!chosen.has(edge.target)) continue;
      const kind = edge.kind || "calls";
      const key = JSON.stringify([edge.source, edge.target, edge.dynamic, kind]);
      if (!edges.has(key)) edges.set(key, { ...edge, [kind]: 0 });
      edges.get(key)[kind] += 1;
    }
  }
  const hidden = ranks.size - chosen.size;
  const origin = state.nodes.get(anchor)?.file;
  const blocks = new Map();
  for (const node of [...nodes]) {
    if (!fileMember(node) || node.file === origin) continue;
    if (!blocks.has(node.file)) {
      blocks.set(node.file, { id: node.file, members: [], external: true });
      if (!chosen.has(node.file)) nodes.push(state.nodes.get(node.file));
      ranks.set(node.file, ranks.get(node.id));
    }
    blocks.get(node.file).members.push(node.id);
  }
  return { nodes, edges: [...edges.values()], ranks, blocks: [...blocks.values()], hidden };
}

function visibleSelection() {
  if (!$("show-hidden").checked && state.hiddenContents.has(state.selected)) return undefined;
  let node = state.nodes.get(state.selected);
  while (node && !state.visible.has(node.id)) node = state.nodes.get(node.parent);
  return node?.id;
}

function expandableSelection(id = state.selected) {
  const node = state.nodes.get(id);
  if (node && (node.kind === "folder" || node.kind === "file") && node.id !== state.view.anchor) return node;
}

function expandSelection(id = state.selected) {
  const node = expandableSelection(id);
  if (node) openStructure(node);
}

function openStructure(node) {
  navigate(node.kind === "folder" ? "directory" : "file", node.kind === "folder" ? node.id : node.file);
}

async function loadCandidates(refresh = false) {
  if ((!refresh && state.candidates) || state.candidateRequest) return state.candidateRequest;
  const graph = state.graph;
  const params = new URLSearchParams({ project: graph.path, revision: graph.project.revision });
  const request = fetchJson(`/api/candidates?${params}`);
  state.candidateRequest = request;
  try {
    const response = await request;
    if (state.graph === graph) state.candidates = response.calls;
  } catch (error) {
    if (state.graph === graph) notify(error.message);
  } finally {
    if (state.graph === graph) {
      state.candidateRequest = null;
      renderCanvas(false, undefined, true);
      if (state.tab === "detail") renderInspector();
    }
  }
}

async function refineFocus(node) {
  if (!["file", "function", "data"].includes(node.kind)) return;
  const { graph, refinements } = state;
  if (refinements.get(node.id)?.status === "running") return;
  const endpoint = "/api/v1/precision";
  const payload = { id: node.id, project: graph.project.id, revision: graph.project.revision };
  const params = new URLSearchParams(payload);
  const start = () => fetchJson(endpoint, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload) });
  const waiting = () => new Promise((resolve) => setTimeout(resolve, 500));
  let warned = false;
  refinements.set(node.id, { status: "running", entries: [] });
  try {
    let report = await start();
    while (state.graph === graph) {
      refinements.set(node.id, report);
      if (state.dynamic && state.selected === node.id && state.tab === "detail") renderInspector();
      if (!warned && state.dynamic && state.view.focus?.id === node.id && report.status === "running" && report.uncached > 2) {
        warned = true;
        $("precision-message").textContent = `正在精查 ${report.uncached} 个函数入口，最多 ${report.budget} 秒，等待可能较长。`;
        $("precision-notice").hidden = false;
      }
      if (report.status === "busy") {
        if (!state.dynamic || state.view.focus?.id !== node.id) return;
        await waiting();
        if (state.graph !== graph || !state.dynamic || state.view.focus?.id !== node.id) return;
        report = await start();
      } else if (report.status === "running") {
        await waiting();
        if (state.graph !== graph) return;
        report = await fetchJson(`${endpoint}?${params}`);
      } else {
        if (report.entries.some((entry) => entry.result === "complete")) {
          await state.candidateRequest;
          if (state.graph === graph) await loadCandidates(true);
        }
        return;
      }
    }
  } catch (error) {
    refinements.set(node.id, { status: "error", message: error.message, entries: [] });
    if (state.graph === graph && state.selected === node.id && state.tab === "detail") renderInspector();
  }
}

function showRefinement(container, node) {
  if (!state.dynamic) return;
  const report = state.refinements.get(node.id);
  if (!report) return;
  const labels = {
    "no-entries": "没有可精查的 Python 函数入口。",
    unavailable: "JARVIS 未启用。当前显示已有调用候选。",
    busy: "正在等待当前项目的精查任务完成。",
    running: `正在精查 · 预算 ${report.budget || 0} 秒`,
    complete: report.uncached ? "精查完成" : "已复用精查缓存",
    partial: "部分入口未完成。当前显示已取得的结果和其他调用候选。",
    error: report.message,
  };
  const panel = section(container, "JARVIS 精查");
  panel.append(element("p", "", labels[report.status] || report.status));
  const results = { complete: "完成", pending: "等待", timeout: "超时", failed: "分析失败" };
  limitedList(panel, report.entries, (entry) => `${entry.qualified} · ${results[entry.result]}`, 10);
  if (report.unmapped) panel.append(element("p", "", `各入口累计有 ${report.unmapped} 对调用缺少唯一的源码位置。`));
}

function toggleFocus() {
  const current = state.view.focus;
  if (current) {
    delete state.view.focus;
    $("precision-notice").hidden = true;
    renderCanvas(false, { ...current.camera, fitted: false });
    renderInspector();
    return;
  }
  const node = state.nodes.get(state.selected);
  if (!node || !state.visible.has(node.id)) return;
  state.view.focus = { id: node.id, camera: canvas.snapshot() };
  renderCanvas(true, undefined, false, true);
  renderInspector();
  if (state.dynamic && !scopeBusy) refineFocus(node);
}

function tidyBlueprint() {
  if (!state.visible.size) return;
  if (!state.view.focus) state.view.compactLayout = true;
  renderCanvas(true, undefined, false, true);
  notify("已整理当前蓝图");
}

function toggleHiddenSelection() {
  const id = state.selected;
  if (!state.visible.has(id)) return;
  if (state.hiddenMarks.has(id)) state.hiddenMarks.delete(id);
  else state.hiddenMarks.add(id);
  renderCanvas(false, undefined, true);
}

function renderCanvasSelection() {
  const id = visibleSelection();
  const node = state.nodes.get(state.selected);
  const expandable = expandableSelection();
  canvas.select(id, state.selected, state.view.mode === "agent");
  $("trace").disabled = !node || node.kind === "folder";
  $("view-expand").disabled = !expandable;
  $("expand-label").textContent = expandable ? `打开 ${expandable.name}` : "展开";
  $("expand-help").textContent = expandable?.kind === "file" ? "查看文件内的定义与关系"
    : expandable ? "查看文件夹内的结构与关系" : "选中文件夹或文件后查看内部结构";
  $("view-up").disabled = state.history.length === 0;
  const canExitFocus = Boolean(state.view.focus);
  $("view-related").disabled = !canExitFocus && !state.visible.has(state.selected);
  $("view-related").setAttribute("aria-pressed", String(canExitFocus));
  $("related-label").textContent = canExitFocus ? "退出聚焦" : "聚焦当前节点";
  $("related-help").textContent = canExitFocus ? "恢复当前画布的完整图谱和视角" : "整理所选节点及其一跳关系";
  const marked = state.hiddenMarks.has(node?.id);
  const inherited = !marked && state.hiddenContents.has(node?.id);
  $("view-hide").disabled = !state.visible.has(node?.id) || inherited;
  $("hide-label").textContent = marked ? "取消隐藏" : "隐藏";
  $("hide-help").textContent = marked ? "清除所选内容的隐藏标记"
    : inherited ? "所选节点随所属块隐藏"
    : "隐藏选中的节点或块及相关连线";
}

function renderCanvas(reset, restoreCamera, keepCamera = false, arrange = false) {
  const { graph, view } = state;
  const anchor = state.nodes.get(view.anchor);
  const isTrace = view.mode === "trace";
  const isFile = view.mode === "file";
  const isAgent = view.mode === "agent";
  $("overview").setAttribute("aria-pressed", String(view.mode === "overview"));
  $("trace").setAttribute("aria-pressed", String(isTrace));
  $("show-imports").closest("label").hidden = isTrace || isFile;
  $("show-columns").closest("label").hidden = !(isTrace || isFile || isAgent) || !graph.columnRelations?.length;
  const context = { overview: "总览图", directory: "子目录图", file: "文件视图", trace: "调用关系", agent: "Agent 证据" }[view.mode];
  $("graph-context").textContent = anchor ? `${context} · ${anchor.name}` : context;
  $("graph-context").title = anchor?.qualified || anchor?.name || context;
  const activeFilters = view.filters || normalEdgeFilters;
  for (const [name, input] of edgeControls) input.checked = activeFilters[name];
  const filters = { ...activeFilters, dynamic: state.dynamic };
  const display = { ...graph, calls: state.dynamic ? [...graph.calls, ...(state.candidates || [])] : graph.calls.filter(allowed),
    requests: (graph.requests || []).filter(allowed), dataRelations: (graph.dataRelations || []).filter(allowed),
    columnRelations: (graph.columnRelations || []).filter(allowed) };
  function buildChart(snapshot) {
    if (isAgent) return evidenceView(state.index, view.anchor, view.evidence);
    if (isTrace) return traceGraph(view.anchor, Number($("depth").value), snapshot, filters);
    if (view.mode === "directory") return directory(state.index, snapshot, view.anchor, filters);
    if (isFile) return fileView(state.index, snapshot, view.anchor, filters);
    return overview(state.index, snapshot, filters);
  }
  const chart = buildChart(display);
  const hidden = hiddenContents(state.index, state.hiddenMarks);
  state.hiddenContents = hidden;
  const revealHidden = $("show-hidden").checked;
  const suppressed = revealHidden ? new Set() : hidden;
  if (view.focus && (suppressed.has(view.focus.id) || !state.nodes.has(view.focus.id))) {
    restoreCamera = { ...view.focus.camera, fitted: false };
    delete view.focus;
    $("precision-notice").hidden = true;
  }
  $("depth-control").hidden = !isTrace || Boolean(view.focus);
  let eligible = isAgent ? evidenceView(state.index, view.anchor, view.evidence, filters) : chart;
  if (suppressed.size && !isTrace && !isFile && !isAgent) {
    // Reproject relations when an endpoint is grouped into another card.
    const visibleEdges = (edges) => edges.filter((edge) => edgeIsVisible(edge, suppressed));
    const projected = buildChart({ ...display, calls: visibleEdges(display.calls), imports: visibleEdges(display.imports),
      references: visibleEdges(display.references || []), requests: visibleEdges(display.requests),
      framework: visibleEdges(display.framework || []),
      dataRelations: visibleEdges(display.dataRelations || []), columnRelations: visibleEdges(display.columnRelations) });
    eligible = { ...chart, edges: projected.edges };
  }
  eligible = omitHidden(eligible, suppressed);
  const focusedNode = state.nodes.get(view.focus?.id);
  if (focusedNode && !eligible.nodes.some(({ id }) => id === focusedNode.id)) {
    eligible = { ...eligible, nodes: [...eligible.nodes, focusedNode] };
  }
  const focus = view.focus ? focusedChart(eligible, view.focus.id, state.index) : null;
  const { nodes: shown, edges: shownEdges, blocks: shownBlocks } = focus || eligible;
  const candidateCount = shownEdges.filter((edge) => edge.dynamic && edge.calls).length;
  $("dispatch-legend").hidden = !candidateCount;
  state.visible = new Set(shown.map((node) => node.id));
  const empty = $("canvas-empty");
  empty.hidden = Boolean(shown.length);
  if (!shown.length) {
    const allHidden = chart.nodes.length && !eligible.nodes.length;
    const waiting = isFile && anchor?.analysisState === "catalog";
    const heading = allHidden ? "当前视图的内容已隐藏" : waiting ? "当前文件尚无分析结果"
      : isFile ? "当前文件没有已索引的定义" : "没有可展示的源码文件";
    const hint = allHidden ? "勾选「隐藏」可查看。" : isFile ? "可以在右侧查看文件源码，或返回上一层。"
      : "打开包含 Python、C++、JavaScript、TypeScript 或 Rust 源码的项目目录。";
    empty.replaceChildren(element("strong", "", heading), element("p", "", hint));
  }
  const blockCount = (shownBlocks || []).length;
  const caption = [
    plural(shown.length - blockCount, "个节点"),
    plural(shownEdges.length, "条关系"),
  ];
  if (blockCount) caption.splice(0, 0, plural(blockCount, "个块"));
  if (chart.hidden) caption.push(`画布还有 ${chart.hidden} 个节点未显示`);
  if (isAgent && view.truncated) caption.push("仅显示部分证据");
  if (isTrace && !chart.edges.length) caption.push("暂无已解析的邻接调用");
  if (focus) caption.push(`一跳聚焦 · 收起 ${eligible.nodes.length - shown.length} 个节点`);
  const hiddenCount = chart.nodes.filter(({ id }) => state.hiddenMarks.has(id)).length;
  if (hiddenCount) caption.push(`${revealHidden ? "已显示" : "已隐藏"} ${hiddenCount} 个标记项`);
  if (candidateCount) caption.push(plural(candidateCount, "条调用候选"));
  if (state.dynamic && state.candidateRequest) caption.push("正在加载调用候选");
  if (!isTrace && graph.warnings.length) caption.push(`${graph.warnings.length} 条扫描提示`);
  $("graph-caption").textContent = caption.join(" · ");
  $("tidy").disabled = !shown.length;
  const layout = focus || (view.compactLayout ? eligible : chart);
  const key = JSON.stringify(view.focus ? [view.mode, view.anchor, "focus"] : [view.mode, view.anchor]);
  if (arrange) canvas.layouts.delete(key);
  canvas.render(layout.nodes, layout.edges, {
    key,
    selected: visibleSelection(),
    blocks: layout.blocks,
    ranks: view.compactLayout ? undefined : layout.ranks,
    added: { nodes: layout.nodes, blocks: layout.blocks || [], edges: [], placements: new Map() },
    shown,
    shownEdges,
    hiddenMarks: state.hiddenMarks,
    hiddenContents: hidden,
    keepCamera,
    reset,
    fit: arrange,
    restoreCamera,
    subtitle: (item) => {
      if (item.kind === "folder") return plural(item.fileCount, "个源码文件");
      if (item.kind === "file") return item.path;
      const location = `${item.path.split("/").at(-1)}:${item.line}`;
      const column = COLUMN_DISPLAY[item.subtype];
      if (!column) return location;
      const table = item.subtype === "sql-column" ? state.nodes.get(item.parent) : null;
      return `${column.label} · ${table?.subtype === "sql-table" ? table.name : location}`;
    },
  });
  renderCanvasSelection();
}

function section(parent, title) {
  const block = element("section", "block");
  block.append(element("h3", "", title));
  parent.append(block);
  return block;
}

function linkItem(parent, title, meta, id) {
  const button = action("", () => selectNode(id), "item");
  button.append(element("strong", "", title), element("small", "", meta));
  parent.append(button);
}

function limitedList(container, values, describe, limit = 20) {
  const list = element("ul", "note-list");
  for (const item of values.slice(0, limit)) list.append(element("li", "", describe(item)));
  if (values.length > limit) list.append(element("li", "", `另有 ${values.length - limit} 项`));
  container.append(list);
}

function readOverview(container) {
  const { graph } = state;
  container.append(element("h2", "", "从这里开始"), element("p", "", "选择文件夹或文件查看结构，也可以从入口查看调用。"));
  const entrySection = section(container, `入口线索 · ${graph.entries.length}`);
  for (const entry of graph.entries.slice(0, 30)) {
    const node = state.nodes.get(entry.id);
    linkItem(entrySection, entry.label, `${entry.reason} · ${node.path}:${node.line}`, node.id);
  }
  if (!graph.entries.length) entrySection.append(element("p", "", "暂未识别到显式入口。可以从总览图或搜索开始。"));
  const scan = section(container, "扫描结果");
  const metrics = element("div", "metrics");
  const files = graph.nodes.filter((node) => node.kind === "file");
  for (const [label, value] of [
    ["文件夹", state.nodes.size - graph.nodes.length - 1], ["源码文件", files.length], ["已解析调用", graph.calls.length],
  ]) {
    const metric = element("div", "metric");
    metric.append(element("strong", "", value), element("small", "", label));
    metrics.append(metric);
  }
  scan.append(metrics);
  const failures = files.filter((node) => node.error);
  if (failures.length || graph.warnings.length) {
    const warnings = section(container, "扫描提示");
    limitedList(warnings, [
      ...failures.map((node) => `${node.path} · ${node.error}`), ...graph.warnings,
    ], (warning) => warning);
  }
}

function selectionHeading(node) {
  const names = { folder: "文件夹", file: "文件", function: "函数", class: "类", type: "类型", variable: "变量", data: "数据", route: "页面路由", query: "查询", script: "脚本" };
  const roles = { page: "页面组件", component: "组件", layout: "布局组件", handler: "路由处理函数" };
  const heading = element("h2", "");
  const type = COLUMN_DISPLAY[node.subtype]?.label ?? (roles[node.frameworkRole] || names[node.kind]);
  heading.append(element("span", "selection-type", `${type}·`), node.name);
  return heading;
}

function modificationRow(node) {
  const row = element("p", "selection-meta");
  const value = element("time", "", "正在读取…");
  row.append(uiIcon("clock"), element("span", "", "最后修改"), value);
  row.title = node.kind === "folder" ? "文件夹内最近更新的源码文件" : "所属源码文件的修改时间";
  const params = new URLSearchParams({ id: node.id, project: state.graph.project.id, revision: state.graph.project.revision });
  fetchJson(`/api/v1/metadata?${params}`).then(({ modifiedAt }) => {
    if (modifiedAt === null) {
      value.textContent = "暂无记录";
      return;
    }
    const date = new Date(modifiedAt);
    value.dateTime = date.toISOString();
    value.textContent = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "medium" }).format(date);
  }).catch(() => { value.textContent = "无法读取"; });
  return row;
}

function openStructureAction(container, node) {
  if (state.view.anchor === node.id) return;
  const button = action(`打开 ${node.name}`, () => openStructure(node), "structure-action");
  button.title = `打开 ${node.name}`;
  button.append(uiIcon("arrow-up-right"));
  container.append(button);
}

function folderDetails(container, node) {
  container.append(selectionHeading(node), element("p", "position", node.qualified),
    modificationRow(node), element("p", "", plural(node.fileCount, "个源码文件")));
  openStructureAction(container, node);
  const contents = section(container, "直接包含");
  for (const child of state.children.get(node.id) || []) {
    linkItem(contents, child.name, child.doc || child.path || child.qualified, child.id);
  }
}

function openEvidence(id, line) {
  selectNode(id);
  state.sourceStart = line;
  state.tab = "source";
  renderInspector();
}

function showCalls(container, title, edges, direction, evidenceLabel = "调用点") {
  const panel = section(container, `${title} · ${edges.length}`);
  if (!edges.length) {
    panel.append(element("p", "", "暂无已解析的调用。"));
    return;
  }
  for (const edge of edges.slice(0, 40)) {
    const other = state.nodes.get(edge[direction]);
    const caller = state.nodes.get(edge.evidenceNode || edge.source);
    const row = element("div", "call-item");
    const bridgeNames = { pybind11: "pybind11", pyo3: "PyO3", "node-api": "Node-API", "python-subprocess": "Python 子进程" };
    const origin = edge.bridge ? ` · 跨语言 · ${bridgeNames[edge.bridge.kind] || edge.bridge.kind}` : edge.refinement ? " · JARVIS 精查"
      : edge.dynamic && edge.analyzer === "pycg" ? " · PyCG" : edge.dynamic ? " · 候选" : "";
    const detail = edge.route || ["render", "event", "route"].includes(edge.kind)
      ? ` · ${edge.label}${edge.dynamic ? " · 候选" : ""}` : "";
    linkItem(row, other.qualified, `${caller.path}:${edge.line}${origin}${detail}`, other.id);
    const evidence = action(evidenceLabel, () => openEvidence(caller.id, edge.line));
    evidence.setAttribute("aria-label", `查看${evidenceLabel} ${caller.path}:${edge.line}`);
    const actions = element("div", "call-actions");
    actions.append(evidence);
    const query = state.nodes.get(edge.target);
    if (query?.kind === "query" && edge.label === "执行查询") {
      actions.append(action("查询源码", () => openEvidence(query.id, query.line)));
      if (query.ormModel) actions.append(action("模型定义", () => openEvidence(query.ormModel)));
    }
    if (edge.bridge) {
      actions.append(action(edge.bridge.kind === "python-subprocess" ? "Python 脚本" : "绑定点",
        () => openEvidence(edge.bridge.node, edge.bridge.line)));
      if (["pyo3", "node-api"].includes(edge.bridge.kind)) actions.append(action("Rust 实现", () => openEvidence(edge.target)));
    }
    if (edge.transport) {
      actions.append(action("fetch 调用点", () => openEvidence(edge.transport.source, edge.transport.line)));
    }
    if (edge.route) {
      actions.append(action("后端路由", () => openEvidence(edge.route.node, edge.route.line)));
    }
    for (const step of edge.routing || []) {
      actions.append(action(step.kind === "rewrite" ? "代理规则" : "路由挂载", () => openEvidence(step.node, step.line)));
    }
    row.append(actions);
    panel.append(row);
  }
  if (edges.length > 40) panel.append(element("p", "", `还有 ${edges.length - 40} 个调用点。`));
}

function codeDetails(container, node) {
  container.append(selectionHeading(node));
  if (node.subtype === "sql-column") container.append(element("p", "position", node.qualified));
  container.append(element("p", "position", `${node.path}:${node.line}`), modificationRow(node));
  if (node.kind === "file") openStructureAction(container, node);
  if (node.kind === "file" && node.analysisState === "catalog") {
    container.append(element("p", "", "已收录文件路径，展开文件视图后分析定义与关系。"));
    return;
  }
  if (node.analysisProgress?.state === "partial") {
    const info = node.analysisProgress;
    const labels = { neighbor: "已定位相邻文件，展开后分析其余关系。", "analyzer-missing": "未找到 rust-analyzer。",
      "neighbor-limit": "已达到相邻文件的分析预算。", unreadable: "源码无法读取或超过单文件限制。",
      incomplete: "语义分析未完成。" };
    const label = info.reason === "budget" ? `已分析 ${info.functionsDone}/${info.functionsTotal} 个函数 · ${info.importsDone}/${info.importsTotal} 个导入位置。`
      : labels[info.reason];
    container.append(element("p", "", `Rust 分析不完整${label ? ` · ${label}` : ""}`));
  }
  if (node.signature) container.append(element("code", "signature", node.signature));
  if (node.dialect) {
    const dialects = { sqlite: "SQLite", mysql: "MySQL", cypher: "Neo4j / Cypher", generic: "通用 SQL" };
    container.append(element("p", "", [dialects[node.dialect], node.database].filter(Boolean).join(" · ")));
  }
  if (node.dynamic) container.append(element("p", "", "候选关系 · 含运行时条件或需确认的映射"));
  if (node.ormModel) {
    const title = node.orm === "django" ? "Django 模型定义" : "SQLAlchemy 模型定义";
    container.append(action(title, () => openEvidence(node.ormModel)));
  }
  if (node.doc) container.append(element("p", "", node.doc));
  if (node.error) container.append(element("p", "", node.error));
  showRefinement(container, node);
  const relations = (state.dataRelations.get(node.id) || []).filter(allowed);
  for (const [kind, noun] of [["write", "写入"], ["read", "读取"]]) {
    const sites = relations.filter((edge) => edge.kind === kind);
    if (sites.length) {
      const label = node.kind === "data" ? `${noun}方` : `${noun}的数据`;
      const neighbor = node.kind === "data" ? (kind === "write" ? "target" : "source")
        : (kind === "write" ? "source" : "target");
      showCalls(container, label, sites, neighbor, `${noun}点`);
    }
  }
  const columns = (state.columnRelations.get(node.id) || []).filter(allowed);
  if (columns.length) {
    for (const [kind, title, direction] of [["column-read", "读取的列", "target"], ["column-write", "写入或输出的列", "source"]]) {
      const sites = columns.filter((edge) => edge.kind === kind);
      if (sites.length) showCalls(container, node.kind === "query" ? title : "查询引用", sites,
        node.kind === "query" ? direction : direction === "source" ? "target" : "source", "查询证据");
    }
    const lineage = columns.filter((edge) => edge.kind === "lineage");
    const upstream = lineage.filter((edge) => edge.source === node.id);
    const downstream = lineage.filter((edge) => edge.target === node.id);
    if (upstream.length) showCalls(container, "上游列", upstream, "target", "血缘证据");
    if (downstream.length) showCalls(container, "下游列", downstream, "source", "血缘证据");
    container.append(action("查看列血缘", () => {
      normalEdgeFilters.columns = true;
      navigate("trace", node.id);
    }));
  }
  if (node.kind === "data") {
    const labels = { constant: "常量", variable: "共享变量", field: "数据字段", "file-resource": "文件资源",
      "sql-table": "数据表或视图", "neo4j-label": "Neo4j 节点标签", "neo4j-relationship": "Neo4j 关系类型" };
    if (!COLUMN_DISPLAY[node.subtype]) container.append(element("p", "", labels[node.subtype] || node.subtype));
    container.append(action("查看数据路径", () => navigate("trace", node.id)));
    const members = (state.children.get(node.id) || []).filter(allowed);
    if (members.length) {
      const block = section(container, `数据列 · ${members.length}`);
      for (const member of members) linkItem(block, member.name, member.qualified, member.id);
    }
    return;
  }
  if (state.view.mode !== "trace" || state.view.anchor !== node.id) {
    container.append(action("查看调用路径", () => navigate("trace", node.id)));
  }
  const children = (state.children.get(node.id) || []).filter(allowed);
  if (children.length) {
    const block = section(container, `内部定义 · ${children.length}`);
    for (const child of children) linkItem(block, child.name, `${child.path}:${child.line}`, child.id);
  }
  showCalls(container, "调用者", (state.incoming.get(node.id) || []).filter(allowed), "source");
  showCalls(container, "调用的定义", (state.outgoing.get(node.id) || []).filter(allowed), "target");
  const refs = state.references.get(node.id) || [];
  if (refs.length) showCalls(container, "其他引用", refs, "source", "引用点");
  const used = state.usedReferences.get(node.id) || [];
  if (used.length) showCalls(container, "引用的定义", used, "target", "引用点");
  if (node.kind === "file" && frontendNode(node)) {
    const imports = state.graph.imports.filter((edge) => edge.source === node.id);
    if (imports.length) showCalls(container, "导入的文件", imports, "target", "导入点");
  }
  const requests = (state.requests.get(node.id) || []).filter((edge) => state.dynamic || !edge.dynamic);
  const sent = requests.filter((edge) => edge.source === node.id);
  const received = requests.filter((edge) => edge.target === node.id);
  if (sent.length) showCalls(container, "发出的请求", sent, "target", "请求点");
  if (received.length) showCalls(container, "处理的请求", received, "source", "请求点");
  const framework = state.framework.get(node.id) || [];
  for (const [kind, label] of [["render", "组件渲染"], ["event", "模板事件"], ["route", "路由关系"]]) {
    const outgoing = framework.filter((edge) => edge.kind === kind && edge.source === node.id);
    const incoming = framework.filter((edge) => edge.kind === kind && edge.target === node.id);
    if (outgoing.length) showCalls(container, label, outgoing, "target", "框架证据");
    if (incoming.length) showCalls(container, `${label} · 来源`, incoming, "source", "框架证据");
  }
  const candidates = state.dynamic ? state.candidates || [] : [];
  const callers = candidates.filter((edge) => edge.target === node.id);
  const callees = candidates.filter((edge) => edge.source === node.id);
  if (callers.length) showCalls(container, "调用候选 · 可能调用者", callers, "source");
  if (callees.length) showCalls(container, "调用候选 · 可能调用", callees, "target");
  const unknown = state.graph.unknown[node.id] || [];
  if (unknown.length) {
    const block = section(container, "其余调用");
    const details = element("details");
    details.append(element("summary", "", `未解析或位于项目外 · ${unknown.length}`));
    limitedList(details, unknown, (item) => `${item.label} · 第 ${item.line} 行`);
    block.append(details);
  }
}

function decorateCode(line, code, language) {
  const frontend = frontendNode({ language });
  const pattern = frontend
    ? /\/\/.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:async|await|class|const|export|from|function|import|interface|let|new|return|type|var|if|else|true|false|null|undefined)\b/g
    : language === "rust"
    ? /\/\/.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])'|\b(?:async|await|const|enum|fn|impl|let|match|mod|mut|pub|return|self|Self|struct|trait|type|unsafe|use|where|if|else|true|false)\b/g
    : language === "cpp"
    ? /\/\/.*$|#\s*\w+|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:auto|class|const|constexpr|extern|namespace|private|public|return|struct|template|void|if|else|for|while|nullptr|true|false)\b/g
    : /#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:async|class|def|from|import|return|if|elif|else|for|in|while|with|yield|raise|try|except|None|True|False)\b/g;
  let offset = 0;
  for (const match of line.matchAll(pattern)) {
    code.append(document.createTextNode(line.slice(offset, match.index)));
    const comment = match[0].startsWith(frontend || language === "cpp" || language === "rust" ? "//" : "#");
    code.append(element("span", comment ? "comment" : "token", match[0]));
    offset = match.index + match[0].length;
  }
  code.append(document.createTextNode(line.slice(offset)));
}

async function readSource(container, node, token) {
  const heading = selectionHeading(node);
  container.replaceChildren(heading, element("p", "", "正在读取源码…"));
  const params = new URLSearchParams({ id: node.id, project: state.graph.path, revision: state.graph.project.revision });
  if (state.sourceStart) params.set("start", state.sourceStart);
  try {
    const source = await fetchJson(`/api/source?${params}`);
    if (token !== sourceToken) return;
    container.replaceChildren(heading, element("p", "position", source.path));
    if (!source.total) {
      container.append(element("p", "", "该文件没有可显示的源码。"));
      return;
    }
    container.append(element("p", "", `第 ${source.start}–${source.end} 行 · 共 ${source.total} 行`));
    const listing = element("pre", "source-code");
    for (const [index, line] of source.lines.entries()) {
      const number = source.start + index;
      const row = element("span", "source-line");
      if (number === (state.sourceStart || node.line)) row.classList.add("marked");
      const count = element("span", "number", number);
      count.setAttribute("aria-hidden", "true");
      const content = element("code");
      decorateCode(line, content, state.nodes.get(node.file)?.language || node.language);
      row.append(count, content);
      listing.append(row);
    }
    container.append(listing);
    const nav = element("div", "source-nav");
    const previous = action("向上翻页", () => {
      state.sourceStart = Math.max(1, source.start - 80);
      renderInspector();
    });
    const next = action("向下翻页", () => {
      state.sourceStart = source.end + 1;
      renderInspector();
    });
    previous.disabled = source.start === 1;
    next.disabled = source.end >= source.total;
    nav.append(previous, next);
    container.append(nav);
  } catch (error) {
    if (token === sourceToken) container.replaceChildren(heading, element("p", "", error.message));
  }
}

function renderInspector() {
  const token = ++sourceToken;
  const container = $("inspection");
  container.replaceChildren();
  container.scrollTop = 0;
  const node = state.nodes.get(state.selected);
  shareAgentSelection(node);
  $("copy-reference").disabled = !node;
  $("source-tab").disabled = !node?.path;
  $("source-tab").setAttribute("aria-pressed", String(state.tab === "source"));
  $("detail-tab").setAttribute("aria-pressed", String(state.tab === "detail"));
  if (!node) readOverview(container);
  else if (node.kind === "folder") folderDetails(container, node);
  else if (state.tab === "source") readSource(container, node, token);
  else codeDetails(container, node);
}

async function fetchJson(path, options) {
  const response = await fetch(path, options);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || "无法读取项目");
  return value;
}

function canvasSession(payload, keepalive = false) {
  return fetchJson("/api/v1/ui/session", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload), keepalive,
  });
}

function shareAgentSelection(node = state.nodes.get(state.selected)) {
  const connection = agentConnection;
  const project = state.graph?.project;
  if (!connection || project?.id !== connection.project) return;
  const selection = node ? { id: node.id, kind: node.kind, qualified: node.qualified, name: node.name,
    ...(node.path ? { path: node.path, line: node.line ?? 1 } : {}) } : null;
  const key = JSON.stringify([project.revision, selection]);
  if (connection.selectionKey === key) return;
  connection.selectionKey = key;
  const selectionSequence = ++connection.selectionSequence;
  canvasSession({ action: "selection", project: project.id, revision: project.revision, view: connection.view,
    selection, selectionSequence }).catch(() => {
    if (agentConnection === connection && connection.selectionSequence === selectionSequence) {
      connection.selectionKey = undefined;
    }
  });
}

function stopAgentLink() {
  const connection = agentConnection;
  if (!connection) return;
  clearTimeout(connection.timer);
  agentConnection = null;
  $("agent-link").setAttribute("aria-pressed", "false");
  canvasSession({ action: "close", project: connection.project, view: connection.view }, true).catch(() => {});
}

async function toggleAgentLink() {
  if (agentConnection) {
    stopAgentLink();
    notify("已关闭 Agent 联动");
    return;
  }
  const graph = state.graph;
  if (!graph) return;
  $("agent-link").disabled = true;
  const project = graph.project.id;
  try {
    const { view } = await canvasSession({ action: "connect", project });
    if (state.graph.project.id !== project || state.graph.scope?.generation !== graph.scope?.generation) {
      await canvasSession({ action: "close", project, view });
      return;
    }
    agentConnection = { project, view, after: 0, selectionSequence: 0 };
    $("agent-link").setAttribute("aria-pressed", "true");
    notify("已开启 Agent 联动，可在对话中直接询问当前选中项。");
    pollAgentView(agentConnection);
  } catch (error) {
    notify(error.message);
  } finally {
    $("agent-link").disabled = false;
  }
}

async function pollAgentView(connection) {
  shareAgentSelection();
  try {
    const { sequence, presentation } = await canvasSession({
      action: "poll", project: connection.project, view: connection.view, after: connection.after,
    });
    if (agentConnection !== connection) return;
    connection.after = sequence;
    if (presentation) await showAgentPresentation(presentation, () => agentConnection === connection);
  } catch (error) {
    if (agentConnection === connection) {
      stopAgentLink();
      notify(error.message);
    }
  } finally {
    if (agentConnection === connection) connection.timer = setTimeout(() => pollAgentView(connection), 1200);
  }
}

async function showAgentPresentation({ reference, edges, truncated }, isCurrent) {
  const previous = state.graph;
  const graph = previous.project.revision === reference.revision ? previous : await fetchJson("/api/project");
  if (!isCurrent()) return;
  if (graph.project.id !== reference.project || graph.project.revision !== reference.revision) {
    notify("图谱范围已变化，请从对话中重新展示证据。");
    return;
  }
  if (state.graph !== previous) return;
  if (graph !== previous) ingest(graph, true, true);
  const node = state.nodes.get(reference.id);
  if (!node) return;
  if (state.view.mode !== "agent") {
    state.history.push({ view: state.view, selected: state.selected, camera: canvas.snapshot() });
  }
  const filters = { ...normalEdgeFilters };
  for (const edge of edges) {
    const name = evidenceFilter(edge.kind);
    if (name) filters[name] = true;
  }
  state.view = { mode: "agent", anchor: node.id, file: node.file, evidence: edges, truncated, filters };
  if (node.dynamic && !state.dynamic) setAnalysisMode(true);
  render(true);
  selectNode(node.id);
  canvas.reveal(node.id);
  if (reference.line) {
    state.tab = "source";
    state.sourceStart = reference.line;
    renderInspector();
  }
}

async function followWorkbenchLink() {
  const hash = location.hash;
  if (!hash.startsWith("#evidence?")) return openReference();
  const params = new URLSearchParams(hash.slice(10));
  const endpoint = `/api/v1/ui/evidence?${params}`;
  try {
    let presentation;
    try {
      presentation = await fetchJson(endpoint);
    } catch (error) {
      const file = `f:${params.get("path")}`;
      if (location.hash !== hash || params.get("project") !== state.graph?.project.id ||
          !state.nodes.has(file) || state.nodes.has(params.get("id"))) throw error;
      await requestScope(file);
      if (location.hash !== hash) return;
      presentation = await fetchJson(endpoint);
    }
    await showAgentPresentation(presentation, () => location.hash === hash);
  } catch (error) {
    if (location.hash === hash) notify(error.message);
  }
}

async function copyReference() {
  const graph = state.graph;
  const id = state.selected;
  if (!graph || !id) return;
  const params = new URLSearchParams({ id, project: graph.project.id, revision: graph.project.revision });
  try {
    const { node, reference } = await fetchJson(`/api/v1/node?${params}`);
    if (state.graph !== graph || state.selected !== id) return;
    const text = JSON.stringify({ name: node.qualified, ...reference,
      ...(agentConnection?.project === graph.project.id ? { view: agentConnection.view } : {}) }, null, 2);
    try {
      await navigator.clipboard.writeText(text);
      notify("已复制节点引用，可粘贴到 agent 上下文");
    } catch {
      $("reference-text").value = text;
      $("reference-dialog").showModal();
      $("reference-text").select();
    }
  } catch (error) {
    notify(error.message);
  }
}

async function openReference() {
  let graph = state.graph;
  const hash = location.hash;
  if (!graph || !hash.startsWith("#node?")) return;
  try {
    const params = new URLSearchParams(hash.slice(6));
    const file = `f:${params.get("path")}`;
    if (graph.scope && params.get("project") === graph.project.id && !state.nodes.has(params.get("id")) && state.nodes.has(file)) {
      const generation = graph.scope.generation;
      await requestScope(file);
      if (state.graph?.scope?.generation !== generation || location.hash !== hash) return;
      graph = state.graph;
    }
    const { project, node, line, relocated } = await fetchJson(`/api/v1/resolve?${hash.slice(6)}`);
    if (state.graph !== graph || location.hash !== hash) return;
    if (graph.project.revision !== project.revision) {
      const fresh = await fetchJson("/api/project");
      if (state.graph !== graph || location.hash !== hash || fresh.project.revision !== project.revision) return;
      ingest(fresh, true);
    }
    if (state.graph.project.revision !== project.revision || location.hash !== hash) return;
    if (node.dynamic && !state.dynamic) setAnalysisMode(true);
    selectNode(node.id);
    if (!state.visible.has(node.id) && node.id !== ROOT) {
      if (node.kind !== "folder" && node.kind !== "class") navigate("file", node.file);
      else if (node.kind === "class") navigate("trace", node.id);
      else if (node.parent === ROOT) navigate("overview");
      else navigate("directory", node.parent);
    }
    canvas.reveal(node.id);
    if (line) {
      state.sourceStart = line;
      state.tab = "source";
      renderInspector();
    }
    if (relocated) notify("图谱已刷新，已定位到当前定义");
  } catch (error) {
    notify(error.message);
  }
}

function notify(message) {
  clearTimeout(noticeTimer);
  $("notice").textContent = message;
  $("notice").hidden = false;
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 4200);
}

function projectPath() {
  return $("project-path").value.trim().replace(/^"(.*)"$/, "$1");
}

async function browseProject() {
  const version = openDialogVersion;
  const dialog = $("open-dialog");
  const button = $("browse-project");
  const errorMessage = $("form-error");
  button.disabled = true;
  button.textContent = "选择目录中…";
  errorMessage.hidden = true;
  try {
    const { path } = await fetchJson("/api/pick-directory", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: projectPath() }),
    });
    if (dialog.open && version === openDialogVersion && path) {
      $("project-path").value = path;
      $("submit").focus();
    }
  } catch (error) {
    if (dialog.open && version === openDialogVersion) {
      errorMessage.textContent = error.message;
      errorMessage.hidden = false;
    }
  } finally {
    button.textContent = "浏览…";
    button.disabled = false;
  }
}

async function load(data, keepSelection = false) {
  const reopenEvidence = keepSelection && state.view.mode === "agent" && location.hash.startsWith("#evidence?");
  $("workspace").setAttribute("aria-busy", "true");
  for (const id of ["rescan", "open", "load-demo", "submit"]) $(id).disabled = true;
  $("form-error").hidden = true;
  try {
    const graph = await fetchJson("/api/project", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
    });
    ingest(graph, keepSelection);
    if (reopenEvidence) await followWorkbenchLink();
    else if (keepSelection) requestScope();
    $("open-dialog").close();
    notify(keepSelection ? "项目已重新扫描" : `已打开 ${graph.name}`);
  } catch (error) {
    if ($("open-dialog").open) {
      $("form-error").textContent = error.message;
      $("form-error").hidden = false;
    } else {
      notify(error.message);
    }
  } finally {
    $("workspace").setAttribute("aria-busy", "false");
    for (const id of ["rescan", "open", "load-demo", "submit"]) $(id).disabled = false;
  }
}

$("search").addEventListener("input", () => { if (state.graph) renderTree(); });
$("scope-more").addEventListener("click", () => requestScope(viewScopeAnchor(), true));
const treeToggle = $("tree-toggle");
function showTree(open) {
  $("project-sidebar").hidden = !open;
  $("workspace").classList.toggle("tree-closed", !open);
  treeToggle.title = open ? "收起项目结构" : "展开项目结构";
  treeToggle.setAttribute("aria-label", treeToggle.title);
  treeToggle.setAttribute("aria-expanded", String(open));
  if (divider.offsetWidth && inspector.offsetWidth > dividerLimits().max) resizeInspector(inspector.offsetWidth);
  else syncDivider();
}

treeToggle.addEventListener("click", () => showTree($("project-sidebar").hidden));

const divider = $("pane-divider");
const inspector = $("inspector");
const workspace = $("workspace");
function dividerLimits() {
  const width = workspace.clientWidth;
  const treeWidth = $("project-sidebar").offsetWidth;
  return { min: 220, max: Math.max(220, Math.min(Math.round(width * .55), width - treeWidth - 308)) };
}

function syncDivider(width = inspector.offsetWidth) {
  if (!divider.offsetWidth) return;
  const { min, max } = dividerLimits();
  divider.setAttribute("aria-valuemin", min);
  divider.setAttribute("aria-valuemax", max);
  divider.setAttribute("aria-valuenow", width);
  divider.setAttribute("aria-valuetext", `${width} 像素`);
}

function resizeInspector(width) {
  const { min, max } = dividerLimits();
  width = Math.round(Math.max(min, Math.min(max, width)));
  workspace.style.setProperty("--detail-width", `${width}px`);
  syncDivider(width);
}

new ResizeObserver(() => {
  if (!divider.offsetWidth) return;
  if (inspector.offsetWidth > dividerLimits().max) resizeInspector(inspector.offsetWidth);
  else syncDivider();
}).observe(workspace);

let resizeDrag = null;
divider.addEventListener("pointerdown", (event) => {
  if (event.button !== 0 || resizeDrag) return;
  event.preventDefault();
  divider.focus({ preventScroll: true });
  divider.setPointerCapture(event.pointerId);
  resizeDrag = { id: event.pointerId, x: event.clientX, width: inspector.offsetWidth };
  workspace.classList.add("resizing");
});
divider.addEventListener("pointermove", (event) => {
  if (resizeDrag?.id === event.pointerId) resizeInspector(resizeDrag.width + resizeDrag.x - event.clientX);
});
divider.addEventListener("lostpointercapture", () => {
  resizeDrag = null;
  workspace.classList.remove("resizing");
});
divider.addEventListener("keydown", (event) => {
  const { min, max } = dividerLimits();
  const step = event.shiftKey ? 64 : 16;
  const widths = { ArrowLeft: inspector.offsetWidth + step, ArrowRight: inspector.offsetWidth - step, Home: min, End: max };
  if (!Object.hasOwn(widths, event.key)) return;
  event.preventDefault();
  resizeInspector(widths[event.key]);
});

document.addEventListener("keydown", (event) => {
  if (event.key === "/" && !event.target.matches("input, select, textarea") && !$("open-dialog").open) {
    event.preventDefault();
    if ($("project-sidebar").hidden) showTree(true);
    $("search").focus();
  }
  if (event.key === "Escape" && !$("open-dialog").open) {
    minimap.dismiss();
    for (const tool of document.querySelectorAll(".canvas-tool:hover, .canvas-tool:has(button:focus-visible), .legend-control")) {
      tool.classList.add("hint-dismissed");
    }
  }
});
for (const tool of document.querySelectorAll(".canvas-tool, .legend-control")) {
  for (const event of ["pointerenter", "focusin"]) {
    tool.addEventListener(event, () => tool.classList.remove("hint-dismissed"));
  }
}
$("overview").addEventListener("click", () => {
  if (!state.graph) return;
  state.selected = "";
  state.tab = "detail";
  if (state.view.mode === "overview") {
    renderCanvasSelection();
    renderTree();
    renderInspector();
    return;
  }
  const root = state.history.find(({ view }) => view.mode === "overview");
  state.history = [];
  state.view = root?.view || { mode: "overview", anchor: "" };
  render(true, root?.camera);
  requestScope();
});
$("trace").addEventListener("click", () => navigate("trace", state.selected));
$("view-expand").addEventListener("click", () => expandSelection());
$("view-up").addEventListener("click", goUp);
$("view-related").addEventListener("click", (event) => {
  event.currentTarget.closest(".canvas-tool").classList.add("hint-dismissed");
  toggleFocus();
});
$("view-hide").addEventListener("click", toggleHiddenSelection);
$("dismiss-precision").addEventListener("click", () => { $("precision-notice").hidden = true; });
function setAnalysisMode(dynamic) {
  state.dynamic = dynamic;
  $("analysis-mode").setAttribute("aria-pressed", String(state.dynamic));
  $("analysis-label").textContent = state.dynamic ? "动态分析" : "静态分析";
  if (!state.dynamic) {
    $("precision-notice").hidden = true;
    if (state.nodes.get(state.selected)?.dynamic) state.selected = "";
    const anchor = state.nodes.get(state.view.anchor);
    if (anchor?.dynamic) state.view = { mode: "file", anchor: anchor.file };
    if (state.nodes.get(state.view.focus?.id)?.dynamic) delete state.view.focus;
  }
  renderTree();
  renderCanvas(false, undefined, true);
  renderInspector();
  if (state.dynamic) {
    loadCandidates();
    const focused = state.nodes.get(state.view.focus?.id);
    if (focused) refineFocus(focused);
  }
}

$("analysis-mode").addEventListener("click", () => {
  if (state.graph) setAnalysisMode(!state.dynamic);
});
for (const [name, input] of edgeControls) {
  input.addEventListener("change", () => {
    if (!state.graph) return;
    const { view } = state;
    (view.filters || normalEdgeFilters)[name] = input.checked;
    renderCanvas(false, undefined, view.mode === "agent");
    if (input.checked && view.mode === "agent" && !view.evidence.some((edge) => evidenceFilter(edge.kind) === name)) {
      notify(`当前证据图未包含${input.labels[0].textContent.trim()}关系`);
    }
  });
}
$("depth").addEventListener("change", () => {
  if (!state.graph) return;
  renderCanvas(false);
  requestScope();
});
$("show-hidden").addEventListener("change", () => { if (state.graph) renderCanvas(false, undefined, true); });
$("detail-tab").addEventListener("click", () => { if (state.graph) { state.tab = "detail"; renderInspector(); } });
$("copy-reference").addEventListener("click", copyReference);
$("agent-link").addEventListener("click", toggleAgentLink);
window.addEventListener("pagehide", stopAgentLink);
window.addEventListener("hashchange", followWorkbenchLink);
$("source-tab").addEventListener("click", () => {
  state.tab = "source";
  state.sourceStart = null;
  renderInspector();
});
$("zoom-out").addEventListener("click", () => canvas.changeZoom(.8));
$("zoom-in").addEventListener("click", () => canvas.changeZoom(1.25));
$("zoom-fit").addEventListener("click", () => canvas.changeZoom(null));
$("open").addEventListener("click", () => {
  openDialogVersion += 1;
  $("project-path").value = state.graph?.path || "";
  $("form-error").hidden = true;
  $("open-dialog").showModal();
  $("project-path").select();
});
$("browse-project").addEventListener("click", browseProject);
$("tidy").addEventListener("click", tidyBlueprint);
$("rescan").addEventListener("click", () => load({}, true));
$("load-demo").addEventListener("click", () => load({ demo: true }));
$("cancel").addEventListener("click", () => $("open-dialog").close());
$("project-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const path = projectPath();
  if (path) load({ path });
});

fetchJson("/api/project").then((graph) => {
  ingest(graph);
  return followWorkbenchLink();
}).catch((error) => {
  $("graph-context").textContent = "项目读取失败";
  $("workspace").setAttribute("aria-busy", "false");
  notify(error.message);
});
