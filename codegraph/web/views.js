export const ROOT = "d:";

export function frontendNode(node) {
  return node?.language === "javascript" || node?.language === "typescript";
}

export function fileMember(node) {
  return ["function", "query", "script"].includes(node?.kind) || ((frontendNode(node) || node?.language === "rust") &&
    ["class", "type", "variable", "route"].includes(node.kind));
}

export function hierarchy(graph) {
  const nodes = new Map();
  const children = new Map();
  const members = new Map();

  function add(node) {
    nodes.set(node.id, node);
    if (!node.parent) return;
    if (!children.has(node.parent)) children.set(node.parent, []);
    children.get(node.parent).push(node);
  }

  for (const node of [...graph.folders, ...graph.nodes]) {
    add(node);
    if (fileMember(node)) {
      if (!members.has(node.file)) members.set(node.file, []);
      members.get(node.file).push(node);
    }
  }
  return { nodes, children, members };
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
  const key = JSON.stringify([source, target, dynamic, kind === "calls" || kind === "imports" ? "dependency" : kind]);
  if (!edges.has(key)) edges.set(key, { source, target, calls: 0, imports: 0, read: 0, write: 0, dynamic });
  const edge = edges.get(key);
  edge[kind] = (edge[kind] || 0) + 1;
}

export function dependencies(graph, filters) {
  return ["calls", "imports", "references", "requests", "framework"].filter((kind) => filters[kind])
    .map((kind) => [kind, graph[kind] || []]);
}

const EVIDENCE_COUNTS = { call: "calls", import: "imports", reference: "references", request: "requests",
  route: "framework", render: "framework", event: "framework" };

export function evidenceFilter(kind) {
  if (kind === "read" || kind === "write") return "data";
  if (kind === "column-read" || kind === "column-write" || kind === "lineage") return "columns";
  return EVIDENCE_COUNTS[kind];
}

export function evidenceView(index, anchor, evidence, filters) {
  const visible = new Set([anchor]);
  const edges = new Map();
  const blocks = new Map();
  const origin = index.nodes.get(anchor)?.file;
  for (const { source, target, kind, status } of evidence) {
    if (filters && !filters[evidenceFilter(kind)]) continue;
    if (!index.nodes.has(source) || !index.nodes.has(target)) continue;
    const key = JSON.stringify([source, target, kind, status]);
    const count = EVIDENCE_COUNTS[kind] || kind;
    // API edges are in display direction. The canvas reverses its internal edges.
    const edge = edges.get(key) || { source: target, target: source, dynamic: status === "candidate", [count]: 0 };
    edge[count] += 1;
    edges.set(key, edge);
    visible.add(source);
    visible.add(target);
  }
  for (const id of [...visible]) {
    const node = index.nodes.get(id);
    if (!fileMember(node) || node.file === origin || !index.nodes.has(node.file)) continue;
    const block = blocks.get(node.file) || addBlock(blocks, node.file, [], true);
    block.members.add(id);
    visible.add(node.file);
  }
  return chart(index, visible, edges, blocks);
}

export function overview(index, graph, filters) {
  const classify = sameLevel(index, ROOT);
  const edges = new Map();
  for (const [kind, relations] of dependencies(graph, filters)) {
    for (const edge of relations) {
      const source = classify(edge.source)?.id;
      const target = classify(edge.target)?.id;
      if (source !== target) edgeBetween(edges, source, target, kind, edge.dynamic);
    }
  }
  const visible = new Set((index.children.get(ROOT) || []).map((node) => node.id));
  const dataSites = new Map();
  for (const site of filters.data ? graph.dataRelations || [] : []) {
    const data = site.kind === "read" ? site.target : site.source;
    if (!dataSites.has(data)) dataSites.set(data, []);
    dataSites.get(data).push(site);
  }
  for (const [id, sites] of dataSites) {
    if (new Set(sites.map((site) => classify(site.evidenceNode)?.id)).size < 2) continue;
    visible.add(id);
    for (const site of sites) {
      const actor = classify(site.evidenceNode)?.id;
      const [from, to] = site.kind === "read" ? [actor, id] : [id, actor];
      edgeBetween(edges, from, to, site.kind, site.dynamic);
    }
  }
  return chart(index, visible, edges, new Map());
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
    const members = (index.members.get(file.id) || []).filter((node) => filters.dynamic || !node.dynamic).map((node) => node.id);
    addBlock(blocks, file.id, members, false);
    for (const id of members) visible.add(id);
  }

  function endpoint(id, local) {
    const node = index.nodes.get(id);
    if (local) return local.kind === "file" && fileMember(node) ? id : local.id;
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
        edgeBetween(edges, from, to, kind, edge.dynamic);
      }
    }
  }
  const data = filters.data ? graph.dataRelations || [] : [];
  const relevantData = new Set(data.flatMap(({ source, target, evidenceNode, kind }) => {
    const id = kind === "read" ? target : source;
    return classify(id) || classify(evidenceNode) ? [id] : [];
  }));
  for (const site of data) {
    const id = site.kind === "read" ? site.target : site.source;
    const code = site.evidenceNode;
    const local = classify(code);
    if (!relevantData.has(id)) continue;
    visible.add(id);
    const block = blocks.get(index.nodes.get(id).file);
    if (block && !block.external) block.members.add(id);
    const actor = endpoint(code, local);
    const [from, to] = site.kind === "read" ? [actor, id] : [id, actor];
    edgeBetween(edges, from, to, site.kind, site.dynamic);
  }
  return chart(index, visible, edges, blocks);
}

export function fileView(index, graph, anchor, filters = { calls: true, data: true }) {
  const visible = new Set((index.members.get(anchor) || []).filter((node) => filters.dynamic || !node.dynamic).map((node) => node.id));
  const blocks = new Map();
  const edges = new Map();

  function include(node) {
    visible.add(node.id);
    if (node.file === anchor || node.kind === "file") return;
    const block = blocks.get(node.file) || addBlock(blocks, node.file, [], true);
    block.members.add(node.id);
    visible.add(node.file);
  }

  for (const [kind, sites] of dependencies(graph, { ...filters, imports: false })) {
    for (const { source, target, dynamic } of sites) {
      const from = index.nodes.get(source);
      const to = index.nodes.get(target);
      if (from?.file !== anchor && to?.file !== anchor) continue;
      if (kind === "calls" && to.kind !== "query" && !frontendNode(from) && !frontendNode(to) &&
          (!fileMember(from) || !fileMember(to))) continue;
      include(from);
      include(to);
      edgeBetween(edges, source, target, kind, dynamic);
    }
  }
  const sites = filters.data ? graph.dataRelations || [] : [];
  const localQueries = new Set((filters.calls ? graph.calls || [] : []).filter(({ source, target }) =>
    index.nodes.get(source)?.file === anchor && index.nodes.get(target)?.kind === "query").map(({ target }) => target));
  const relevant = new Set(sites.flatMap(({ source, target, evidenceNode, kind }) => {
    const data = kind === "read" ? target : source;
    return localQueries.has(evidenceNode) || [data, evidenceNode].some((id) => index.nodes.get(id)?.file === anchor) ? [data] : [];
  }));
  for (const { source, target, kind, dynamic } of sites) {
    if (!relevant.has(kind === "read" ? target : source)) continue;
    include(index.nodes.get(source));
    include(index.nodes.get(target));
    edgeBetween(edges, source, target, kind, dynamic);
  }
  for (const { source, target, evidenceNode, kind, dynamic } of filters.columns ? graph.columnRelations || [] : []) {
    if (!localQueries.has(evidenceNode) && ![source, target, evidenceNode].some((id) => index.nodes.get(id)?.file === anchor)) continue;
    include(index.nodes.get(source));
    include(index.nodes.get(target));
    edgeBetween(edges, source, target, kind, dynamic);
  }
  return chart(index, visible, edges, blocks);
}

export function hiddenContents(index, marked) {
  const hidden = new Set(marked);
  for (const id of hidden) {
    for (const child of index.children.get(id) || []) hidden.add(child.id);
  }
  return hidden;
}

export function edgeIsVisible({ source, target }, hidden) {
  return !hidden.has(source) && !hidden.has(target);
}

export function omitHidden(chart, hidden) {
  if (!hidden.size) return chart;
  return {
    ...chart,
    nodes: chart.nodes.filter(({ id }) => !hidden.has(id)),
    edges: chart.edges.filter((edge) => edgeIsVisible(edge, hidden)),
    blocks: (chart.blocks || []).filter(({ id }) => !hidden.has(id))
      .map((block) => ({ ...block, members: block.members.filter((id) => !hidden.has(id)) })),
  };
}

export function focusedChart(chart, anchor, index) {
  const groups = new Map((chart.blocks || []).map(({ id, members }) => [id, members]));
  const anchors = new Set([anchor, ...(groups.get(anchor) || [])]);
  // For objects without a drawn block, use the definitions in the current chart.
  if (!groups.has(anchor)) {
    for (const { id } of chart.nodes) {
      let owner = index.nodes.get(id)?.parent;
      while (owner && owner !== anchor) owner = index.nodes.get(owner)?.parent;
      if (owner === anchor) anchors.add(id);
    }
  }
  const visible = new Set(anchors);
  const edges = chart.edges.filter(({ source, target }) => anchors.has(source) || anchors.has(target));
  for (const { source, target } of edges) {
    visible.add(source);
    visible.add(target);
  }
  for (const [id, members] of groups) {
    if (members.some((member) => visible.has(member))) visible.add(id);
  }
  return {
    nodes: chart.nodes.filter(({ id }) => visible.has(id)),
    edges,
    blocks: (chart.blocks || []).filter(({ id }) => visible.has(id))
      .map((block) => ({ ...block, members: block.members.filter((id) => visible.has(id)) })),
  };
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

export function addRelatedDependencies(chart, index, detections, filters, openFile) {
  const idOf = ({ source, target, dynamic }) => JSON.stringify([source, target, Boolean(dynamic)]);
  const existing = new Map(chart.edges.map((edge) => [idOf(edge), edge]));
  const visible = new Set(chart.nodes.map((node) => node.id));
  const added = new Map();
  const placements = new Map();
  const nodes = [...chart.nodes];
  const filesToGroup = new Map();

  function reveal(id, anchor) {
    if (visible.has(id)) return;
    nodes.push(index.nodes.get(id));
    visible.add(id);
    placements.set(id, anchor);
  }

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
        reveal(id, anchor);
        const node = index.nodes.get(id);
        if (node.kind === "function" && node.file !== openFile && !filesToGroup.has(node.file)) {
          filesToGroup.set(node.file, anchor);
        }
      }
    }
  }

  const originalBlocks = chart.blocks || [];
  // An added import can reveal a file whose functions were already visible in a call trace.
  if (added.size) {
    for (const node of nodes) {
      if (node.kind === "function" && node.file !== openFile && placements.has(node.file)
          && !filesToGroup.has(node.file)) filesToGroup.set(node.file, placements.get(node.file));
    }
  }
  if (!filesToGroup.size) return { nodes, edges: [...added.values()], placements, blocks: originalBlocks };
  const blocks = new Map();
  const formerOwners = new Map();
  for (const block of originalBlocks) {
    addBlock(blocks, block.id, block.members, block.external);
    for (const member of block.members) formerOwners.set(member, block.id);
  }
  for (const [file, anchor] of filesToGroup) {
    reveal(file, anchor);
    const parent = blocks.get(formerOwners.get(file));
    if (!blocks.has(file)) addBlock(blocks, file, [], Boolean(openFile) || Boolean(parent?.external));
    // The expanded file has its own block, so it leaves any enclosing folder's file list.
    if (parent) {
      parent.members.delete(file);
      if (!parent.members.size) blocks.delete(parent.id);
    }
  }
  for (const node of nodes) {
    if (node.kind === "function" && filesToGroup.has(node.file)) blocks.get(node.file).members.add(node.id);
  }
  return { nodes, edges: [...added.values()], placements,
    blocks: [...blocks.values()].map((block) => ({ ...block, members: [...block.members] })) };
}
