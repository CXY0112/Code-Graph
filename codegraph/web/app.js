import { Canvas, element, kindIcon } from "./graph.js";
import { ROOT, hierarchy, overview, directory, fileView, relatedDependencies, addRelatedDependencies } from "./views.js";

const $ = (id) => document.getElementById(id);
const state = {
  graph: null, nodes: new Map(), children: new Map(), incoming: new Map(), outgoing: new Map(),
  expanded: new Set(), selected: "", view: { mode: "overview", anchor: "" }, history: [],
  visible: new Set(), tab: "detail", sourceStart: null,
};
const canvas = new Canvas($("viewport"), $("stage"), selectNode, $("zoom-level"));
let sourceToken = 0;
let noticeTimer = 0;
let openDialogVersion = 0;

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

function ingest(graph, keepSelection = false) {
  const previous = keepSelection ? state.nodes.get(state.selected) : null;
  state.graph = graph;
  state.index = hierarchy(graph.nodes);
  state.nodes = state.index.nodes;
  state.children = state.index.children;
  state.incoming = new Map();
  state.outgoing = new Map();
  state.history = [];
  canvas.layouts.clear();
  for (const edge of graph.calls) {
    appendTo(state.outgoing, edge.source, edge);
    appendTo(state.incoming, edge.target, edge);
  }
  if (!keepSelection) {
    state.selected = "";
    state.expanded.clear();
    $("search").value = "";
  }
  if (!keepSelection || !state.nodes.has(state.view.anchor)) {
    state.view = { mode: "overview", anchor: "" };
  } else {
    state.view = { mode: state.view.mode, anchor: state.view.anchor };
  }
  if (previous?.path) {
    const matches = graph.nodes.filter((node) => node.path === previous.path
      && node.kind === previous.kind && node.qualified === previous.qualified);
    state.selected = matches.length === 1 ? matches[0].id : "";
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
  render(true);
}

function selectNode(id) {
  const node = state.nodes.get(id);
  if (!node) return;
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
  state.view = { mode, anchor };
  if (anchor) state.expanded.add(anchor);
  render(true);
  return state.view;
}

function goUp() {
  const previous = state.history.pop();
  if (!previous) return;
  state.view = previous.view;
  state.selected = previous.selected;
  state.tab = "detail";
  state.sourceStart = null;
  render(true, previous.camera);
}

function treeRow(node, depth, searchResult = false) {
  const row = element("div", "tree-row");
  row.style.paddingLeft = `${8 + depth * 13}px`;
  row.classList.toggle("active", state.selected === node.id);
  const children = state.children.get(node.id) || [];
  const open = state.expanded.has(node.id);
  if (children.length && !searchResult) {
    const toggle = action(open ? "⌄" : "›", () => {
      if (open) state.expanded.delete(node.id);
      else state.expanded.add(node.id);
      renderTree();
    }, "disclosure");
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", `${open ? "折叠" : "展开"} ${node.name}`);
    toggle.dataset.focus = `toggle:${node.id}`;
    row.append(toggle);
  } else {
    row.append(element("span", "disclosure"));
  }
  const button = action("", () => selectNode(node.id), "tree-hit");
  button.dataset.focus = node.id;
  button.title = node.qualified || node.name;
  if (state.selected === node.id) button.setAttribute("aria-current", "true");
  button.append(kindIcon(node.kind), element("span", "name", searchResult ? node.qualified : node.name));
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
    const matches = [...state.nodes.values()].filter((node) => node.id !== ROOT &&
      [node.name, node.path, node.qualified].some((part) => part?.toLocaleLowerCase().includes(term)));
    matches.sort((a, b) => Number(b.name.toLocaleLowerCase() === term) - Number(a.name.toLocaleLowerCase() === term));
    fragment.append(element("p", "tree-caption", `搜索结果 · ${matches.length}`));
    for (const node of matches.slice(0, 100)) fragment.append(treeRow(node, 0, true));
    if (!matches.length) fragment.append(element("p", "tree-empty", "没有匹配的文件夹、文件、类或函数。"));
  } else {
    const folderCount = state.nodes.size - state.graph.nodes.length - 1;
    fragment.append(element("p", "tree-caption", `${folderCount} 个文件夹 · ${state.nodes.get(ROOT).fileCount} 个文件`));
    function branch(node, depth) {
      fragment.append(treeRow(node, depth));
      if (!state.expanded.has(node.id)) return;
      for (const child of state.children.get(node.id) || []) branch(child, depth + 1);
    }
    for (const node of state.children.get(ROOT) || []) branch(node, 0);
  }
  tree.replaceChildren(fragment);
  if (refocus) [...tree.querySelectorAll("[data-focus]")].find((button) => button.dataset.focus === refocus)?.focus();
}

function traceGraph(anchor, depth) {
  const ranks = new Map([[anchor, 0]]);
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
          if (!ranks.has(neighbor)) ranks.set(neighbor, hop * sign);
        }
      }
      frontier = next;
    }
  }
  traverse(state.outgoing, 1);
  traverse(state.incoming, -1);
  const limit = 50;
  const chosen = new Set([...ranks.keys()].slice(0, limit));
  // Give direct callers room when the selected function has many callees.
  if (ranks.size > limit) {
    const ordered = [...ranks].sort(([, a], [, b]) => Math.abs(a) - Math.abs(b));
    chosen.clear();
    for (const [id] of ordered.slice(0, limit)) chosen.add(id);
  }
  const nodes = [...chosen].map((id) => state.nodes.get(id));
  const edges = new Map();
  for (const id of chosen) {
    for (const edge of state.outgoing.get(id) || []) {
      if (!chosen.has(edge.target)) continue;
      const key = JSON.stringify([edge.source, edge.target]);
      if (!edges.has(key)) edges.set(key, { ...edge, calls: 0 });
      edges.get(key).calls += 1;
    }
  }
  return { nodes, edges: [...edges.values()], ranks, hidden: ranks.size - nodes.length };
}

function visibleSelection() {
  let node = state.nodes.get(state.selected);
  while (node && !state.visible.has(node.id)) node = state.nodes.get(node.parent);
  return node?.id;
}

function expandableSelection() {
  const node = state.nodes.get(state.selected);
  if (node && (node.kind === "folder" || node.kind === "file") && node.id !== state.view.anchor) return node;
}

function openStructure(node) {
  navigate(node.kind === "folder" ? "directory" : "file", node.kind === "folder" ? node.id : node.file);
}

async function detectRelated(node) {
  const { graph, view, index } = state;
  view.detections ??= new Map();
  const previous = view.detections.get(node.id);
  if (previous?.pending) return;
  const pending = node.kind === "function";
  const report = { edges: relatedDependencies(index, graph, node), candidates: previous?.candidates || [], pending };
  view.detections.set(node.id, report);
  renderCanvas(false, undefined, true);
  if (!pending) return;
  const params = new URLSearchParams({ id: node.id, project: graph.path });
  try {
    const response = await fetchJson(`/api/dispatch?${params}`);
    report.candidates = response.calls.filter((edge) => index.nodes.has(edge.source) && index.nodes.has(edge.target));
  } catch (error) {
    report.error = error.message;
  } finally {
    report.pending = false;
    if (state.graph === graph && state.view === view) {
      renderCanvas(false, undefined, true);
      if (state.tab === "detail") renderInspector();
    }
  }
}

function renderCanvasSelection() {
  const id = visibleSelection();
  const node = state.nodes.get(state.selected);
  const expandable = expandableSelection();
  canvas.select(id, state.selected);
  $("trace").disabled = !node || node.kind === "folder";
  $("view-expand").disabled = !expandable;
  const expandLabels = {
    folder: ["展开文件夹", "打开子目录图"],
    file: ["展开文件", "打开文件视图"],
  };
  const [label, help] = expandLabels[expandable?.kind] ||
    ["展开", "选中文件夹或文件后查看内部结构"];
  $("expand-label").textContent = label;
  $("expand-help").textContent = help;
  $("view-up").disabled = state.history.length === 0;
  const canDetect = ["folder", "file", "function"].includes(node?.kind);
  const pending = state.view.detections?.get(node?.id)?.pending;
  $("view-related").disabled = !canDetect || Boolean(pending);
  $("related-help").textContent = node?.kind === "function" ? "在当前图谱补充直接调用和动态派发候选"
    : canDetect ? "在当前图谱补充该范围的调用和导入关系" : "选中文件夹、文件或函数后检测关系";
}

function renderCanvas(reset, restoreCamera, keepCamera = false) {
  const { graph, view } = state;
  const anchor = state.nodes.get(view.anchor);
  const isTrace = view.mode === "trace";
  const isFile = view.mode === "file";
  $("overview").setAttribute("aria-pressed", String(view.mode === "overview"));
  $("trace").setAttribute("aria-pressed", String(isTrace));
  document.querySelector(".edge-options").hidden = isTrace || isFile;
  $("depth-control").hidden = !isTrace;
  const context = { overview: "总览图", directory: "子目录图", file: "文件视图", trace: "调用关系" }[view.mode];
  $("graph-context").textContent = anchor ? `${context} · ${anchor.name}` : context;
  $("graph-context").title = anchor?.qualified || anchor?.name || context;
  const filters = { calls: isTrace || isFile || $("show-calls").checked,
    imports: isTrace || isFile || $("show-imports").checked };
  let chart;
  if (isTrace) chart = traceGraph(view.anchor, Number($("depth").value));
  else if (view.mode === "directory") chart = directory(state.index, graph, view.anchor, filters);
  else if (isFile) chart = fileView(state.index, graph, view.anchor);
  else chart = overview(state.index, graph, filters);
  const detections = view.detections || new Map();
  const added = addRelatedDependencies(chart, state.index, detections, filters);
  const candidateCount = added.edges.filter((edge) => edge.dynamic).length;
  $("dispatch-legend").hidden = !candidateCount;
  state.visible = new Set(added.nodes.map((node) => node.id));
  const empty = $("canvas-empty");
  empty.hidden = Boolean(added.nodes.length);
  if (!added.nodes.length) empty.replaceChildren(element("strong", "",
    isFile ? "当前文件没有函数定义" : "没有可展示的 Python 文件"),
  element("p", "", isFile ? "可以在右侧查看文件源码，或返回上一层。" : "打开包含 .py 文件的项目目录。"));
  const blockCount = chart.blocks?.length || 0;
  const caption = [
    plural(added.nodes.length - blockCount, "个节点"),
    plural(chart.edges.length, isTrace || isFile ? "条调用关系" : "条依赖关系"),
  ];
  if (blockCount) caption.splice(0, 0, plural(blockCount, "个块"));
  if (chart.hidden) caption.push(`画布还有 ${chart.hidden} 个节点未显示`);
  if (isTrace && !chart.edges.length) caption.push("暂无已解析的邻接调用");
  if (detections.size) {
    const reports = [...detections.values()];
    const error = reports.find((report) => report.error)?.error;
    caption.push(plural(added.edges.length - candidateCount, "条补充关系"));
    if (candidateCount) caption.push(plural(candidateCount, "条动态派发候选"));
    if (reports.some((report) => report.pending)) caption.push("正在追踪动态派发");
    if (error) caption.push(`动态派发检测失败 · ${error}`);
  }
  if (!isTrace && graph.warnings.length) caption.push(`${graph.warnings.length} 条扫描提示`);
  $("graph-caption").textContent = caption.join(" · ");
  canvas.render(chart.nodes, chart.edges, {
    key: JSON.stringify([view.mode, view.anchor]),
    selected: visibleSelection(),
    blocks: chart.blocks,
    ranks: chart.ranks,
    added,
    keepCamera,
    reset,
    restoreCamera,
    subtitle: (item) => item.kind === "folder" ? plural(item.fileCount, "个 Python 文件")
      : item.kind === "file" ? item.path : `${added.placements.has(item.id) ? item.path : item.path.split("/").at(-1)}:${item.line}`,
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
    ["文件夹", state.nodes.size - graph.nodes.length - 1], ["Python 文件", files.length], ["已解析调用", graph.calls.length],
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
  const names = { folder: "文件夹", file: "文件", function: "函数", class: "类" };
  const heading = element("h2", "");
  heading.append(element("span", "selection-type", `${names[node.kind]}·`), node.name);
  return heading;
}

function folderDetails(container, node) {
  container.append(selectionHeading(node), element("p", "position", node.qualified),
    element("p", "", plural(node.fileCount, "个 Python 文件")));
  if (state.view.anchor !== node.id) {
    container.append(action("打开子目录图", () => openStructure(node)));
  }
  const contents = section(container, "直接包含");
  for (const child of state.children.get(node.id) || []) {
    linkItem(contents, child.name, child.doc || child.path || child.qualified, child.id);
  }
}

function showCalls(container, title, edges, direction) {
  const panel = section(container, `${title} · ${edges.length}`);
  if (!edges.length) {
    panel.append(element("p", "", "暂无已解析的调用。"));
    return;
  }
  for (const edge of edges.slice(0, 40)) {
    const other = state.nodes.get(edge[direction]);
    const caller = state.nodes.get(edge.source);
    const row = element("div", "call-item");
    linkItem(row, other.qualified, `${caller.path}:${edge.line}`, other.id);
    const evidence = action("调用点", () => {
      selectNode(caller.id);
      state.sourceStart = edge.line;
      state.tab = "source";
      renderInspector();
    }, "button");
    evidence.setAttribute("aria-label", `查看调用点 ${caller.path}:${edge.line}`);
    row.append(evidence);
    panel.append(row);
  }
  if (edges.length > 40) panel.append(element("p", "", `还有 ${edges.length - 40} 个调用点。`));
}

function codeDetails(container, node) {
  container.append(selectionHeading(node),
    element("p", "position", `${node.path}:${node.line}`));
  if (node.signature) container.append(element("code", "signature", node.signature));
  if (node.doc) container.append(element("p", "", node.doc));
  if (node.error) container.append(element("p", "", node.error));
  if (state.view.mode !== "trace" || state.view.anchor !== node.id) {
    container.append(action("查看调用路径", () => navigate("trace", node.id)));
  }
  const children = state.children.get(node.id) || [];
  if (children.length) {
    const block = section(container, `内部定义 · ${children.length}`);
    for (const child of children) linkItem(block, child.name, `${child.path}:${child.line}`, child.id);
  }
  showCalls(container, "调用者", state.incoming.get(node.id) || [], "source");
  showCalls(container, "调用的定义", state.outgoing.get(node.id) || [], "target");
  const candidates = [...new Map([...(state.view.detections?.values() || [])]
    .flatMap(({ candidates }) => candidates)
    .map((edge) => [JSON.stringify([edge.source, edge.target, edge.line]), edge])).values()];
  const callers = candidates.filter((edge) => edge.target === node.id);
  const callees = candidates.filter((edge) => edge.source === node.id);
  if (callers.length) showCalls(container, "动态派发 · 可能调用者", callers, "source");
  if (callees.length) showCalls(container, "动态派发 · 可能调用", callees, "target");
  const unknown = state.graph.unknown[node.id] || [];
  if (unknown.length) {
    const block = section(container, "其余调用");
    const details = element("details");
    details.append(element("summary", "", `未解析或位于项目外 · ${unknown.length}`));
    limitedList(details, unknown, (item) => `${item.label} · 第 ${item.line} 行`);
    block.append(details);
  }
}

function decorateCode(line, code) {
  const pattern = /#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:async|class|def|from|import|return|if|elif|else|for|in|while|with|yield|raise|try|except|None|True|False)\b/g;
  let offset = 0;
  for (const match of line.matchAll(pattern)) {
    code.append(document.createTextNode(line.slice(offset, match.index)));
    code.append(element("span", match[0].startsWith("#") ? "comment" : "token", match[0]));
    offset = match.index + match[0].length;
  }
  code.append(document.createTextNode(line.slice(offset)));
}

async function readSource(container, node, token) {
  const heading = selectionHeading(node);
  container.replaceChildren(heading, element("p", "", "正在读取源码…"));
  const params = new URLSearchParams({ id: node.id, project: state.graph.path });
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
      decorateCode(line, content);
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
  $("workspace").setAttribute("aria-busy", "true");
  for (const id of ["refresh", "open", "load-demo", "submit"]) $(id).disabled = true;
  $("form-error").hidden = true;
  try {
    const graph = await fetchJson("/api/project", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
    });
    ingest(graph, keepSelection);
    $("open-dialog").close();
    notify(keepSelection ? "蓝图已刷新" : `已打开 ${graph.name}`);
  } catch (error) {
    if ($("open-dialog").open) {
      $("form-error").textContent = error.message;
      $("form-error").hidden = false;
    } else {
      notify(error.message);
    }
  } finally {
    $("workspace").setAttribute("aria-busy", "false");
    for (const id of ["refresh", "open", "load-demo", "submit"]) $(id).disabled = false;
  }
}

$("search").addEventListener("input", () => { if (state.graph) renderTree(); });
const treeToggle = $("tree-toggle");
function showTree(open) {
  $("project-sidebar").hidden = !open;
  $("workspace").classList.toggle("tree-closed", !open);
  treeToggle.textContent = open ? "收起项目结构" : "展开项目结构";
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
    for (const tool of document.querySelectorAll(".canvas-tool:hover, .canvas-tool:has(button:focus-visible)")) {
      tool.classList.add("hint-dismissed");
    }
  }
});
for (const tool of document.querySelectorAll(".canvas-tool")) {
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
});
$("trace").addEventListener("click", () => navigate("trace", state.selected));
$("view-expand").addEventListener("click", () => {
  const node = expandableSelection();
  if (node) openStructure(node);
});
$("view-up").addEventListener("click", goUp);
$("view-related").addEventListener("click", () => {
  const node = state.nodes.get(state.selected);
  if (node) detectRelated(node);
});
for (const id of ["show-calls", "show-imports", "depth"]) {
  $(id).addEventListener("change", () => { if (state.graph) renderCanvas(false); });
}
$("detail-tab").addEventListener("click", () => { if (state.graph) { state.tab = "detail"; renderInspector(); } });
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
$("refresh").addEventListener("click", () => load({}, true));
$("load-demo").addEventListener("click", () => load({ demo: true }));
$("cancel").addEventListener("click", () => $("open-dialog").close());
$("project-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const path = projectPath();
  if (path) load({ path });
});

fetchJson("/api/project").then((graph) => ingest(graph)).catch((error) => {
  $("graph-context").textContent = "项目读取失败";
  $("workspace").setAttribute("aria-busy", "false");
  notify(error.message);
});
