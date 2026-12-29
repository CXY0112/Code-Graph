export const ROOT = "d:";

export function hierarchy(symbols) {
  const root = { id: ROOT, kind: "folder", name: "项目根目录", qualified: ".", fileCount: 0 };
  const nodes = new Map([[ROOT, root]]);
  const children = new Map();
  const functions = new Map();

  function add(node) {
    nodes.set(node.id, node);
    if (!children.has(node.parent)) children.set(node.parent, []);
    children.get(node.parent).push(node);
  }

  for (const symbol of symbols) {
    const file = `f:${symbol.path}`;
    if (symbol.kind === "file") {
      const segments = symbol.path.split("/").slice(0, -1);
      root.fileCount += 1;
      let parent = ROOT;
      for (const [i, name] of segments.entries()) {
        const qualified = segments.slice(0, i + 1).join("/");
        const id = `d:${qualified}`;
        if (!nodes.has(id)) add({ id, parent, kind: "folder", name, qualified, fileCount: 0 });
        nodes.get(id).fileCount += 1;
        parent = id;
      }
      add({ ...symbol, parent, file });
    } else {
      const node = { ...symbol, file };
      add(node);
      if (node.kind === "function") {
        if (!functions.has(file)) functions.set(file, []);
        functions.get(file).push(node);
      }
    }
  }
  return { nodes, children, functions };
}

function sameLevel(index, ancestor) {
  const cache = new Map();
  return (id) => {
    if (cache.has(id)) return cache.get(id);
    let node = index.nodes.get(id);
    while (node && node.parent !== ancestor) node = index.nodes.get(node.parent);
    cache.set(id, node);
    return node;
  };
}

function edgeBetween(edges, source, target, kind, dynamic = false) {
  if (!source || !target) return;
  const key = JSON.stringify([source, target, dynamic]);
  if (!edges.has(key)) edges.set(key, { source, target, calls: 0, imports: 0, dynamic });
  edges.get(key)[kind] += 1;
}

function dependencies(graph, filters) {
  return [["calls", graph.calls], ["imports", graph.imports]].filter(([kind]) => filters[kind]);
}

export function overview(index, graph, filters) {
  const classify = sameLevel(index, ROOT);
  const edges = new Map();
  for (const [kind, relations] of dependencies(graph, filters)) {
    for (const edge of relations) {
      const source = classify(edge.source)?.id;
      const target = classify(edge.target)?.id;
      if (source !== target) edgeBetween(edges, source, target, kind);
    }
  }
  return { nodes: index.children.get(ROOT) || [], edges: [...edges.values()] };
}

function addBlock(blocks, id, members, external) {
  const block = { id, members: new Set(members), external };
  blocks.set(id, block);
  return block;
}

function chart(index, visible, edges, blocks) {
  return {
    nodes: [...visible].map((id) => index.nodes.get(id)),
    edges: [...edges.values()],
    blocks: [...blocks.values()].map((block) => ({ ...block, members: [...block.members] })),
  };
}

export function directory(index, graph, anchor, filters) {
  const direct = index.children.get(anchor) || [];
  const classify = sameLevel(index, anchor);
  const visible = new Set(direct.map((node) => node.id));
  const blocks = new Map();
  const edges = new Map();

  for (const file of direct.filter((node) => node.kind === "file")) {
    const members = (index.functions.get(file.id) || []).map((fn) => fn.id);
    addBlock(blocks, file.id, members, false);
    for (const id of members) visible.add(id);
  }

  function endpoint(id, local) {
    const node = index.nodes.get(id);
    if (local) return local.kind === "file" && node.kind === "function" ? id : local.id;
    const file = index.nodes.get(node.file);
    const folder = file.parent;
    const block = blocks.get(folder) || addBlock(blocks, folder, [], true);
    block.members.add(file.id);
    visible.add(folder);
    visible.add(file.id);
    return file.id;
  }

  for (const [kind, relations] of dependencies(graph, filters)) {
    for (const edge of relations) {
      const source = classify(edge.source);
      const target = classify(edge.target);
      if (!source && !target) continue;
      if (source && source === target && source.kind === "folder") continue;
      const from = endpoint(edge.source, source);
      const to = endpoint(edge.target, target);
      if (from !== to || (kind === "calls" && index.nodes.get(from).kind === "function")) {
        edgeBetween(edges, from, to, kind);
      }
    }
  }
  return chart(index, visible, edges, blocks);
}

export function fileView(index, graph, anchor) {
  const visible = new Set((index.functions.get(anchor) || []).map((node) => node.id));
  const blocks = new Map();
  const edges = new Map();

  for (const { source, target } of graph.calls) {
    const caller = index.nodes.get(source);
    const callee = index.nodes.get(target);
    if (caller?.kind !== "function" || callee?.kind !== "function") continue;
    if (caller.file !== anchor && callee.file !== anchor) continue;
    edgeBetween(edges, source, target, "calls");
    for (const node of [caller, callee]) {
      if (node.file === anchor) continue;
      const block = blocks.get(node.file) || addBlock(blocks, node.file, [], true);
      block.members.add(node.id);
      visible.add(node.file);
      visible.add(node.id);
    }
  }
  return chart(index, visible, edges, blocks);
}

export function relatedDependencies(index, graph, node) {
  const inFolder = node.kind === "folder" && sameLevel(index, node.id);
  const edges = new Map();
  for (const [kind, relations] of [["calls", graph.calls], ["imports", graph.imports]]) {
    if (node.kind === "function" && kind === "imports") continue;
    for (const { source, target } of relations) {
      const from = index.nodes.get(source);
      const to = index.nodes.get(target);
      if (inFolder) {
        if (Boolean(inFolder(source)) !== Boolean(inFolder(target))) {
          edgeBetween(edges, from.file, to.file, kind);
        }
      } else {
        const key = node.kind === "file" ? "file" : "id";
        if (from[key] === node.id || to[key] === node.id) edgeBetween(edges, source, target, kind);
      }
    }
  }
  return [...edges.values()];
}

export function addRelatedDependencies(chart, index, detections, filters) {
  const idOf = ({ source, target, dynamic }) => JSON.stringify([source, target, Boolean(dynamic)]);
  const existing = new Map(chart.edges.map((edge) => [idOf(edge), edge]));
  const visible = new Set(chart.nodes.map((node) => node.id));
  const added = new Map();
  const placements = new Map();
  const nodes = [...chart.nodes];

  for (const [anchor, { edges, candidates }] of detections) {
    for (const edge of [...edges, ...candidates]) {
      const key = idOf(edge);
      const current = existing.get(key) || {};
      const calls = current.calls ? 0 : edge.dynamic ? 1 : filters.calls ? edge.calls : 0;
      const imports = filters.imports && !current.imports ? edge.imports : 0;
      if (!calls && !imports) continue;
      const previous = added.get(key);
      added.set(key, { ...edge, calls: Math.max(previous?.calls || 0, calls),
        imports: Math.max(previous?.imports || 0, imports), anchors: [...(previous?.anchors || []), anchor] });
      for (const id of [edge.source, edge.target]) {
        if (visible.has(id)) continue;
        nodes.push(index.nodes.get(id));
        visible.add(id);
        placements.set(id, anchor);
      }
    }
  }
  return { nodes, edges: [...added.values()], placements };
}
