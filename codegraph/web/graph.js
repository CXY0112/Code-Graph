const SVG = "http://www.w3.org/2000/svg";
const CARD_WIDTH = 184;
const CARD_HEIGHT = 61;
const COLUMN_GAP = 62;
const ROW_GAP = 38;
const PADDING = 38;
const TOOL_CLEARANCE = 60;
const ROWS_PER_COLUMN = 7;
const MIN_SCALE = .025;
const MAX_SCALE = 2.5;
const PORT_GAP = 11;
const BLOCK_PADDING = 14;
const MEMBER_GAP = 24;

export function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

export const COLUMN_DISPLAY = {
  "sql-column": { label: "表字段", icon: "table" },
  "sql-result-column": { label: "查询结果列", icon: "arrow-up-right" },
};

export function uiIcon(name) {
  const icon = svg("svg", { class: "ui-icon", "aria-hidden": "true" });
  icon.append(svg("use", { href: `/icons.svg#${name}` }),
    svg("use", { class: "icon-pixel", href: `/icons.svg#px-${name}` }));
  return icon;
}

export function kindIcon(kind, subtype) {
  const shapes = { folder: "folder", file: "file-code", class: "cube", function: "function", data: "database",
    type: "cube", variable: "code", route: "arrow-up-right", query: "table", script: "file-code" };
  const column = COLUMN_DISPLAY[subtype];
  const icon = element("span", `kind ${kind}${column ? ` ${subtype}` : ""}`);
  icon.append(uiIcon(column?.icon || shapes[kind] || "code"));
  return icon;
}

function svg(tag, attrs) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}

function getRanks(nodes, edges) {
  const ranks = new Map(nodes.map((node) => [node.id, 0]));
  const incoming = new Map(nodes.map((node) => [node.id, 0]));
  const outgoing = new Map(nodes.map((node) => [node.id, []]));
  for (const edge of edges) {
    if (edge.source === edge.target) continue;
    incoming.set(edge.target, incoming.get(edge.target) + 1);
    outgoing.get(edge.source).push(edge.target);
  }
  const pending = new Set(ranks.keys());
  const queue = [...pending].filter((id) => !incoming.get(id));
  while (pending.size) {
    // Use a stable starting point when a dependency cycle has no source.
    const id = queue.shift() ?? pending.values().next().value;
    pending.delete(id);
    for (const target of outgoing.get(id)) {
      if (!pending.has(target)) continue;
      ranks.set(target, Math.max(ranks.get(target), ranks.get(id) + 1));
      incoming.set(target, incoming.get(target) - 1);
      if (!incoming.get(target)) queue.push(target);
    }
  }
  return ranks;
}

function layout(nodes, edges, ranks, sizes = new Map()) {
  const columns = new Map();
  const positions = new Map();
  ranks ??= getRanks(nodes, edges);
  for (const node of nodes) {
    const rank = ranks.get(node.id) ?? 0;
    if (!columns.has(rank)) columns.set(rank, []);
    columns.get(rank).push(node);
  }
  if (edges.length === 0 && columns.size === 1) {
    columns.clear();
    const perColumn = Math.ceil(nodes.length / Math.min(4, Math.ceil(Math.sqrt(nodes.length))));
    for (const [index, node] of nodes.entries()) {
      const rank = Math.floor(index / perColumn);
      if (!columns.has(rank)) columns.set(rank, []);
      columns.get(rank).push(node);
    }
  }
  const ordered = [...columns].sort(([a], [b]) => a - b).flatMap(([, column]) => {
    const perColumn = Math.ceil(column.length / Math.ceil(column.length / ROWS_PER_COLUMN));
    const subcolumns = [];
    for (let start = 0; start < column.length; start += perColumn) {
      subcolumns.push(column.slice(start, start + perColumn));
    }
    return subcolumns;
  });
  const heights = ordered.map((column) =>
    column.reduce((sum, node) => sum + (sizes.get(node.id)?.height ?? CARD_HEIGHT) + ROW_GAP, -ROW_GAP));
  const height = Math.max(...heights);
  let x = PADDING;
  for (const [index, column] of ordered.entries()) {
    let y = PADDING + (height - heights[index]) / 2;
    for (const node of column) {
      positions.set(node.id, { x, y });
      y += (sizes.get(node.id)?.height ?? CARD_HEIGHT) + ROW_GAP;
    }
    x += Math.max(...column.map((node) => sizes.get(node.id)?.width ?? CARD_WIDTH)) + COLUMN_GAP;
  }
  return positions;
}

function blockMetrics(blocks) {
  const owners = new Map();
  const sizes = new Map();
  for (const { id, members } of blocks) {
    for (const member of members) owners.set(member, id);
    const columns = Math.min(3, Math.max(1, Math.ceil(Math.sqrt(members.length))));
    const rows = Math.ceil(members.length / columns);
    sizes.set(id, {
      columns,
      width: 2 * BLOCK_PADDING + columns * CARD_WIDTH + (columns - 1) * MEMBER_GAP,
      height: 2 * BLOCK_PADDING + CARD_HEIGHT + rows * (CARD_HEIGHT + MEMBER_GAP),
    });
  }
  return { owners, sizes };
}

function positionMembers(positions, { id, members }, { columns }) {
  const header = positions.get(id);
  for (const [index, member] of members.entries()) {
    positions.set(member, {
      x: header.x + (index % columns) * (CARD_WIDTH + MEMBER_GAP),
      y: header.y + (1 + Math.floor(index / columns)) * (CARD_HEIGHT + MEMBER_GAP),
    });
  }
}

function blockLayout(nodes, edges, blocks, ranks) {
  const { owners, sizes } = blockMetrics(blocks);
  const projected = new Map();
  for (const edge of edges) {
    const source = owners.get(edge.source) || edge.source;
    const target = owners.get(edge.target) || edge.target;
    if (source !== target) projected.set(JSON.stringify([source, target]), { source, target });
  }
  const representatives = nodes.filter((node) => !owners.has(node.id));
  const positions = layout(representatives, [...projected.values()], ranks, sizes);
  for (const block of blocks) {
    const origin = positions.get(block.id);
    positions.set(block.id, { x: origin.x + BLOCK_PADDING, y: origin.y + BLOCK_PADDING });
    positionMembers(positions, block, sizes.get(block.id));
  }
  return { positions, owners, sizes };
}

function placeRelated(positions, sizes, placements, custom, previous, preferred) {
  const occupied = [];
  function bounds(id, { x, y }) {
    const block = sizes.get(id);
    const left = x - (block ? BLOCK_PADDING : 0);
    const top = y - (block ? BLOCK_PADDING : 0);
    return { left, top, right: left + (block?.width ?? CARD_WIDTH),
      bottom: top + (block?.height ?? CARD_HEIGHT) };
  }
  function available(id, point) {
    const card = bounds(id, point);
    return !occupied.some(({ left, top, right, bottom }) => card.left < right + MEMBER_GAP
      && card.right + MEMBER_GAP > left && card.top < bottom + MEMBER_GAP && card.bottom + MEMBER_GAP > top);
  }
  for (const [id, point] of positions) occupied.push(bounds(id, point));
  // Retain manually placed cards and previous detection results before placing new ones.
  for (const id of placements.keys()) {
    const moved = custom.get(id);
    const old = moved || previous?.get(id) || preferred.get(id);
    const point = old && ((!sizes.has(id) && moved) || available(id, old)) ? old : null;
    if (point) {
      positions.set(id, { ...point });
      occupied.push(bounds(id, point));
    }
  }
  const slots = new Map();
  for (const [id, anchor] of placements) {
    if (positions.has(id)) continue;
    const origin = positions.get(anchor) || previous?.get(anchor) || preferred.get(anchor)
      || positions.values().next().value || { x: PADDING, y: PADDING };
    let slot = slots.get(anchor) || 0;
    let point;
    do {
      const row = slot % 7;
      point = { x: origin.x + (Math.floor(slot / 7) + 1) * (CARD_WIDTH + COLUMN_GAP),
        y: origin.y + (row % 2 ? -(row + 1) / 2 : row / 2) * (CARD_HEIGHT + ROW_GAP) };
      slot += 1;
    } while (!available(id, point));
    slots.set(anchor, slot);
    positions.set(id, point);
    occupied.push(bounds(id, point));
  }
}

function addRelatedLayout(arrangement, baseBlocks, added, custom, previous, previousOwners) {
  const { positions } = arrangement;
  if (added.blocks === baseBlocks || (!added.blocks.length && !baseBlocks.length)) {
    placeRelated(positions, arrangement.sizes, added.placements, custom, previous, new Map());
    return { ...arrangement, changed: false };
  }
  const { owners, sizes } = blockMetrics(added.blocks);
  const oldMembers = new Map(baseBlocks.map((block) => [block.id, block.members]));
  const changed = added.blocks.filter((block) => {
    const old = oldMembers.get(block.id);
    return !old || old.length !== block.members.length || old.some((member, i) => member !== block.members[i]);
  });
  const preferred = new Map(positions);
  const placements = new Map();
  for (const block of changed) {
    positions.delete(block.id);
    placements.set(block.id, added.placements.get(block.id) || block.id);
    for (const member of block.members) positions.delete(member);
  }
  for (const id of positions.keys()) {
    if (arrangement.owners.get(id) === owners.get(id)) continue;
    positions.delete(id);
    if (!owners.has(id)) placements.set(id, id);
  }
  for (const [id, anchor] of added.placements) {
    if (!owners.has(id) && !positions.has(id)) placements.set(id, owners.get(anchor) || anchor);
  }
  placeRelated(positions, sizes, placements, custom, previous, preferred);
  for (const block of changed) {
    const size = sizes.get(block.id);
    positionMembers(positions, block, size);
    const header = positions.get(block.id);
    const old = previous?.get(block.id);
    if (!old) continue;
    for (const member of block.members) {
      const moved = custom.get(member);
      if (!moved || previousOwners?.get(member) !== block.id) continue;
      const dx = moved.x - old.x;
      const dy = moved.y - old.y;
      if (dx < 0 || dx + CARD_WIDTH > size.width - 2 * BLOCK_PADDING
          || dy < CARD_HEIGHT + 8 || dy + CARD_HEIGHT > size.height - 2 * BLOCK_PADDING) continue;
      const point = { x: header.x + dx, y: header.y + dy };
      if (block.members.some((other) => {
        const position = positions.get(other);
        return other !== member && Math.abs(point.x - position.x) < CARD_WIDTH && Math.abs(point.y - position.y) < CARD_HEIGHT;
      })) continue;
      positions.set(member, point);
    }
  }
  return { owners, sizes, changed: Boolean(changed.length) };
}

const NORMALS = { left: [-1, 0], right: [1, 0], top: [0, -1], bottom: [0, 1] };

function connectionSides(source, target) {
  const dx = target.x - source.x;
  const dy = target.y - source.y;
  if (source === target) return ["right", "right"];
  if (Math.abs(dx) < CARD_WIDTH + 10 && Math.abs(dy) >= CARD_HEIGHT) {
    return dy > 0 ? ["bottom", "top"] : ["top", "bottom"];
  }
  if (dx === 0) return ["right", "right"];
  return dx > 0 ? ["right", "left"] : ["left", "right"];
}

function placePorts(positions, edges) {
  const grouped = new Map();
  function port(id, other, side, index, incoming) {
    const entry = { index, incoming, side, node: positions.get(id), other: positions.get(other) };
    const key = JSON.stringify([id, side]);
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(entry);
    return entry;
  }
  const pairs = edges.map(({ source, target }, index) => {
    const [out, into] = connectionSides(positions.get(source), positions.get(target));
    return [port(source, target, out, index, false), port(target, source, into, index, true)];
  });
  for (const entries of grouped.values()) {
    const [nx, ny] = NORMALS[entries[0].side];
    const axis = nx ? "y" : "x";
    const span = nx ? CARD_HEIGHT : CARD_WIDTH;
    entries.sort((a, b) => a.other[axis] - b.other[axis] || a.index - b.index);
    const gap = entries.length > 1 ? Math.min(PORT_GAP, (span - 18) / (entries.length - 1)) : 0;
    for (const [index, entry] of entries.entries()) {
      const offset = (index - (entries.length - 1) / 2) * gap;
      const arrowGap = entry.incoming ? 2.5 : 0;
      entry.x = entry.node.x + CARD_WIDTH * (1 + nx) / 2 + Math.abs(ny) * offset + nx * arrowGap;
      entry.y = entry.node.y + CARD_HEIGHT * (1 + ny) / 2 + Math.abs(nx) * offset + ny * arrowGap;
    }
  }
  return pairs;
}

function segment(start, end, out = [1, 0], into = [-1, 0], distance = (end.x - start.x) / 3) {
  return `C ${start.x + out[0] * distance} ${start.y + out[1] * distance}, ${end.x + into[0] * distance} ${end.y + into[1] * distance}, ${end.x} ${end.y}`;
}

function weight(t) {
  const x = Math.max(0, Math.min(1, t));
  return x * x * (3 - 2 * x);
}

function smoothSegments(points) {
  const spans = points.slice(1).map((point, i) => Math.abs(point.x - points[i].x));
  const slopes = spans.map((span, i) => (points[i + 1].y - points[i].y) / span);
  const tangents = points.map((_, i) => {
    if (points.length === 2) return 0;
    if (i === 0) return slopes[0] * .65;
    if (i === points.length - 1) return slopes.at(-1) * .65;
    const before = slopes[i - 1];
    const after = slopes[i];
    if (before * after <= 0) return 0;
    // A shared tangent keeps the turn continuous without overshooting the
    // adjacent heights and putting the wire back through a card.
    const firstWeight = 2 * spans[i] + spans[i - 1];
    const secondWeight = spans[i] + 2 * spans[i - 1];
    return (firstWeight + secondWeight) / (firstWeight / before + secondWeight / after);
  });
  return points.slice(1).map((end, i) => {
    const start = points[i];
    const dx = (end.x - start.x) / 3;
    const dy = spans[i] / 3;
    return {
      start,
      end,
      first: { x: start.x + dx, y: start.y + tangents[i] * dy },
      second: { x: end.x - dx, y: end.y - tangents[i + 1] * dy },
    };
  });
}

function heightAt({ start, end, first, second }, x) {
  const t = (x - start.x) / (end.x - start.x);
  const u = 1 - t;
  return u ** 3 * start.y + 3 * u ** 2 * t * first.y + 3 * u * t ** 2 * second.y + t ** 3 * end.y;
}

function crossingCards(segments, cards) {
  return cards.filter((box) => segments.some((curve) => {
    const { start, end } = curve;
    const low = Math.max(box.left, Math.min(start.x, end.x));
    const high = Math.min(box.right, Math.max(start.x, end.x));
    if (low >= high) return false;
    const y1 = heightAt(curve, low);
    const y2 = heightAt(curve, high);
    const peak = curve.peak;
    const y3 = peak && peak.x > low && peak.x < high ? peak.y : y1;
    return Math.max(y1, y2, y3) >= box.top && Math.min(y1, y2, y3) <= box.bottom;
  }));
}

function roundDetour(start, end, crossed, cards, route, margin) {
  const dx = end.x - start.x;
  const dy = end.y - start.y;
  const bend = route.points[1];
  const side = Math.sign(bend.y - start.y - dy * weight((bend.x - start.x) / dx));
  let lift = 0;
  for (const box of crossed) {
    const limit = side < 0 ? box.top - margin : box.bottom + margin;
    for (const x of [box.left, box.right]) {
      const t = Math.max(.025, Math.min(.975, (x - start.x) / dx));
      const required = (limit - start.y - dy * weight(t)) / (3 * t * (1 - t));
      lift = Math.max(lift, side * required);
    }
  }
  if (lift === 0) return route;
  const arc = smoothSegments([start, end])[0];
  arc.first.y += side * lift;
  arc.second.y += side * lift;
  // With equal control point offsets, the derivative has one interior zero.
  const peakX = start.x + dx * (1 + dy / (side * (lift + Math.hypot(lift, dy)))) / 2;
  arc.peak = { x: peakX, y: heightAt(arc, peakX) };
  const farthest = Math.max(...route.points.map(({ y }) => side * y));
  if (side * arc.peak.y > farthest + Math.min(60, Math.abs(dx) * .18)) return route;
  if (crossingCards([arc], cards).length > route.crossings) return route;
  return { points: [start, arc.peak, end], segments: [arc] };
}

function detour(start, end, cards, index) {
  const direct = smoothSegments([start, end]);
  const crossed = crossingCards(direct, cards);
  if (!crossed.length) return { points: [start, end], segments: direct };
  const dx = end.x - start.x;
  const positions = crossed.flatMap((box) => [(box.left - start.x) / dx, (box.right - start.x) / dx]);
  const pre = Math.max(.08, Math.min(.67, Math.min(...positions) - .025));
  const post = Math.min(.92, Math.max(.33, Math.max(...positions) + .025));
  const margin = 12 + index % 5 * 4;
  const above = Math.min(...crossed.map((box) => box.top)) - margin;
  const below = Math.max(...crossed.map((box) => box.bottom)) + margin;
  const sweep = 14 + index % 3 * 5;
  // Enter and leave the gap on opposite sides of the blocked span so the
  // curve bends near the affected cards instead of circling the whole graph.
  const choices = [[start, end]];
  for (const [lane, side] of [[above, -1], [below, 1]]) {
    const first = { x: start.x + dx * pre, y: lane };
    const last = { x: start.x + dx * post, y: lane };
    const farther = Math.abs(start.y - lane) > Math.abs(end.y - lane) ? last : first;
    farther.y += side * sweep;
    choices.push([start, first, last, end]);
  }
  const scored = choices.map((points) => {
    const segments = smoothSegments(points);
    return {
      points, segments,
      crossings: crossingCards(segments, cards).length,
      bend: points.slice(1, -1).reduce((sum, point) =>
        sum + Math.abs(point.y - start.y - (end.y - start.y) * weight((point.x - start.x) / dx)), 0),
    };
  });
  scored.sort((a, b) => a.crossings - b.crossings || a.bend - b.bend);
  const route = scored[0];
  return route.points.length === 2 ? route : roundDetour(start, end, crossed, cards, route, margin);
}

function geometry(start, end, boxes, index) {
  const out = NORMALS[start.side];
  const into = NORMALS[end.side];
  const begin = `M ${start.x} ${start.y}`;
  if (out[0] && into[0] === -out[0] && (end.x - start.x) * out[0] > 0) {
    const left = Math.min(start.x, end.x);
    const right = Math.max(start.x, end.x);
    const cards = boxes.filter((box) => box.node !== start.node && box.node !== end.node
      && box.left < right && box.right > left);
    const lead = Math.min(12, (right - left) / 4);
    const approach = { x: end.x + into[0] * lead, y: end.y };
    const { points, segments } = detour(start, approach, cards, index);
    const d = segments.map(({ first, second, end }) =>
      `C ${first.x} ${first.y}, ${second.x} ${second.y}, ${end.x} ${end.y}`).join(" ");
    const { second } = segments.at(-1);
    const rise = (approach.y - second.y) * lead / (3 * Math.abs(approach.x - second.x));
    const bend = Math.max(-lead / 2, Math.min(lead / 2, rise));
    // Blend the last part of the detour into a normal at the receiving side.
    const arrival = `C ${approach.x - into[0] * lead / 3} ${approach.y + bend}, ${end.x + into[0] * lead / 3} ${end.y}, ${end.x} ${end.y}`;
    return { d: `${begin} ${d} ${arrival}`, points: [...points, end] };
  }
  const distance = Math.max(20, Math.min(90, Math.hypot(end.x - start.x, end.y - start.y) * .43));
  return { d: `${begin} ${segment(start, end, out, into, distance)}`, points: [start, end] };
}

export class Minimap {
  constructor(control, toggle, panel) {
    this.panel = panel;
    this.toggle = toggle;
    this.bitmap = panel.querySelector("canvas");
    this.outline = panel.querySelector(".minimap-viewport");
    this.empty = panel.querySelector(".minimap-empty");
    this.pinned = false;
    this.preview = false;
    this.frame = 0;
    control.addEventListener("pointerenter", ({ pointerType }) => {
      if (pointerType === "touch") return;
      this.preview = true;
      this.updatePanel();
    });
    control.addEventListener("pointerleave", () => {
      this.preview = false;
      this.updatePanel();
    });
    for (const button of [toggle, panel]) {
      button.addEventListener("click", () => this.pinned ? this.dismiss() : this.pin());
    }
  }

  pin() {
    this.pinned = true;
    this.updatePanel();
  }

  dismiss() {
    if (this.panel.hidden) return;
    this.pinned = false;
    this.preview = false;
    if (document.activeElement === this.panel) this.toggle.focus({ preventScroll: true });
    this.updatePanel();
  }

  updatePanel() {
    this.toggle.setAttribute("aria-pressed", String(this.pinned));
    this.panel.setAttribute("aria-label", this.pinned ? "收起缩略图" : "固定缩略图");
    this.panel.hidden = !this.pinned && !this.preview;
    this.schedule();
  }

  setGraph(scene) {
    this.scene = scene;
    this.dirty = true;
    this.schedule();
  }

  setCamera(camera, width, height) {
    this.camera = { ...camera, width, height };
    this.schedule();
  }

  schedule() {
    if (this.panel.hidden || this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      if (this.panel.hidden) return;
      if (this.dirty) this.drawGraph();
      this.drawViewport();
    });
  }

  drawGraph() {
    const { width, height } = this.bitmap;
    const context = this.bitmap.getContext("2d");
    context.resetTransform();
    context.clearRect(0, 0, width, height);
    this.dirty = false;
    this.projection = null;
    this.empty.hidden = Boolean(this.scene);
    if (!this.scene) return;

    const { bounds, blocks, nodes, positions } = this.scene;
    const graphWidth = bounds.right - bounds.left;
    const graphHeight = bounds.bottom - bounds.top;
    const scale = Math.min((width - 32) / graphWidth, (height - 32) / graphHeight);
    const x = (width - graphWidth * scale) / 2 - bounds.left * scale;
    const y = (height - graphHeight * scale) / 2 - bounds.top * scale;
    this.projection = { x, y, scale };
    context.setTransform(scale, 0, 0, scale, x, y);

    const style = getComputedStyle(this.bitmap);
    const color = (token) => style.getPropertyValue(token).trim();
    const tones = { folder: color("--minimap-folder"), function: color("--accent"), data: color("--edge-read") };
    for (const block of blocks.values()) {
      const header = positions.get(block.id);
      context.fillStyle = color(block.external ? "--external-block" : "--local-block");
      context.fillRect(header.x - BLOCK_PADDING, header.y - BLOCK_PADDING, block.width, block.height);
    }
    for (const { id, kind } of nodes) {
      const { x: left, y: top } = positions.get(id);
      context.fillStyle = tones[kind] || color("--muted");
      context.fillRect(left, top, CARD_WIDTH, blocks.has(id) ? CARD_HEIGHT / 3 : CARD_HEIGHT);
    }
  }

  drawViewport() {
    if (!this.projection || !this.camera) {
      this.outline.hidden = true;
      return;
    }
    const { width, height } = this.bitmap;
    const { x, y, scale } = this.camera;
    const projection = this.projection;
    const ratio = projection.scale / scale;
    const left = projection.x - x * ratio;
    const top = projection.y - y * ratio;
    const clip = (value, limit) => Math.max(0, Math.min(value, limit));
    const x1 = clip(left, width);
    const y1 = clip(top, height);
    const x2 = clip(left + this.camera.width * ratio, width);
    const y2 = clip(top + this.camera.height * ratio, height);
    this.outline.hidden = x1 >= x2 || y1 >= y2;
    if (this.outline.hidden) return;
    this.outline.style.left = `${x1 / width * 100}%`;
    this.outline.style.top = `${y1 / height * 100}%`;
    this.outline.style.width = `${(x2 - x1) / width * 100}%`;
    this.outline.style.height = `${(y2 - y1) / height * 100}%`;
  }
}

export class Canvas {
  constructor(viewport, stage, { onSelect, onExpand, zoomLevel, minimap }) {
    this.viewport = viewport;
    this.stage = stage;
    this.onSelect = onSelect;
    this.zoomLevel = zoomLevel;
    this.minimap = minimap;
    this.camera = { x: 0, y: 0, scale: 1 };
    this.fitted = false;
    this.drag = null;
    this.layouts = new Map();
    new ResizeObserver(() => {
      if (this.fitted) this.fit();
      else this.updateMinimapCamera();
    }).observe(viewport);
    viewport.addEventListener("pointerdown", (event) => this.startPan(event));
    viewport.addEventListener("pointermove", (event) => this.movePan(event));
    for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
      viewport.addEventListener(name, (event) => this.endPan(event));
    }
    viewport.addEventListener("wheel", (event) => {
      if (!this.world) return;
      event.preventDefault();
      if (this.drag?.card) return;
      const bounds = viewport.getBoundingClientRect();
      const multiplier = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? bounds.height : 1;
      const delta = Math.max(-240, Math.min(240, event.deltaY * multiplier));
      this.changeZoom(Math.exp(-delta * (event.ctrlKey ? .006 : .002)),
        event.clientX - bounds.left, event.clientY - bounds.top);
    }, { passive: false });
    viewport.addEventListener("keydown", (event) => this.onKey(event));
    viewport.addEventListener("click", (event) => {
      if (this.suppressClick && event.detail > 0) {
        event.stopPropagation();
        return;
      }
      if (!event.target.closest(".graph-node")) this.onSelect("");
    }, { capture: true });
    viewport.addEventListener("dblclick", (event) => {
      const card = event.target.closest(".graph-node");
      if (card && !this.suppressClick) onExpand(card.dataset.id);
    });
    stage.addEventListener("focusin", (event) => {
      if (event.target.matches(".graph-node:focus-visible")) this.reveal(event.target.dataset.id);
    });
  }

  render(baseNodes, baseEdges, { key, selected, ranks, blocks = [], added, subtitle, reset = false, restoreCamera,
    keepCamera, fit = false, shown, shownEdges, hiddenMarks, hiddenContents }) {
    const restoreFocus = this.stage.contains(document.activeElement) ? document.activeElement.dataset.id : "";
    const needsInitialFrame = reset || (!this.world && !keepCamera);
    this.finishDrag();
    this.stage.replaceChildren();
    this.world = null;
    this.cards = new Map();
    this.lines = [];
    this.blocks = new Map();
    if (!shown.length) {
      this.zoomLevel.textContent = "";
      this.minimap?.setGraph(null);
      return;
    }
    const previousPositions = this.layoutKey === key ? this.positions : null;
    const previousOwners = this.layoutKey === key ? this.owners : null;
    this.layoutKey = key;
    const arrangement = blockLayout(baseNodes, baseEdges.filter((edge) => !edge.dynamic), blocks, ranks);
    this.positions = arrangement.positions;
    if (!this.layouts.has(key)) this.layouts.set(key, new Map());
    this.customPositions = this.layouts.get(key);
    for (const id of this.positions.keys()) {
      const moved = this.customPositions.get(id);
      if (moved) this.positions.set(id, { ...moved });
    }
    const related = addRelatedLayout(arrangement, blocks, added, this.customPositions, previousPositions, previousOwners);
    this.owners = related.owners;
    this.displayNodes = shown;
    this.displayed = new Set(shown.map(({ id }) => id));
    const world = element("div", "world");
    for (const block of added.blocks) {
      if (!this.displayed.has(block.id)) continue;
      const surface = element("div", `graph-block${block.external ? " external" : ""}`);
      surface.classList.toggle("temporarily-hidden", hiddenMarks.has(block.id));
      surface.dataset.block = block.id;
      surface.setAttribute("aria-hidden", "true");
      const members = block.members.filter((id) => this.displayed.has(id));
      this.blocks.set(block.id, { ...block, members, ...related.sizes.get(block.id), surface });
      this.placeBlock(this.blocks.get(block.id));
      world.append(surface);
    }
    const wires = svg("svg", { class: "wires", width: 1, height: 1, "aria-hidden": "true" });
    const defs = svg("defs", {});
    for (const [kind, color] of [["call", "var(--edge-call)"], ["import", "var(--edge-import)"],
      ["muted", "var(--edge-muted)"], ["dynamic", "var(--edge-dynamic)"], ["dynamic-muted", "var(--edge-dynamic-muted)"],
      ["read", "var(--edge-read)"], ["write", "var(--edge-write)"], ["reference", "var(--edge-reference)"],
      ["request", "var(--edge-request)"], ["request-candidate", "var(--edge-request)"], ["framework", "var(--edge-framework)"],
      ["lineage", "var(--edge-lineage)"]]) {
      const marker = svg("marker", { id: `arrow-${kind}`, markerWidth: 7, markerHeight: 4.5,
        markerUnits: "userSpaceOnUse", refX: 7, refY: 2.25, orient: "auto", viewBox: "0 0 7 4.5" });
      marker.append(svg("path", { fill: color, d: "M 0 0 L 7 2.25 L 0 4.5 Z" }));
      defs.append(marker);
    }
    wires.append(defs);
    this.wireBase = svg("g", {});
    this.wireActive = svg("g", {});
    wires.append(this.wireBase, this.wireActive);
    this.lines = shownEdges.map(({ source: consumer, target: provider, calls, dynamic, anchors, read, write, references, requests, framework,
      lineage, "column-read": columnRead, "column-write": columnWrite }) => {
      const kind = requests ? (dynamic ? "request-candidate" : "request")
        : framework ? "framework" : dynamic ? "dynamic" : lineage ? "lineage" : read || columnRead ? "read" : write || columnWrite ? "write"
          : references ? "reference" : calls ? "call" : "import";
      const path = svg("path", { class: `wire ${kind}`, "marker-end": `url(#arrow-${kind})` });
      this.wireBase.append(path);
      return { source: provider, target: consumer, kind, path, anchors };
    });
    this.updateWires();
    world.append(wires);
    let refocus = null;
    for (const node of shown) {
      const button = element("button", "graph-node");
      const directlyHidden = hiddenMarks.has(node.id);
      button.classList.toggle("data-node", node.kind === "data");
      button.classList.toggle("temporarily-hidden", directlyHidden);
      const column = COLUMN_DISPLAY[node.subtype];
      if (column) button.classList.add(node.subtype);
      const block = this.blocks.get(node.id);
      const owner = this.blocks.get(this.owners.get(node.id));
      button.classList.toggle("external-file", node.kind === "file" && Boolean(block?.external || owner?.external));
      if (block) {
        button.classList.add("block-title");
        button.classList.toggle("external", block.external);
      }
      if (owner) button.dataset.owner = owner.id;
      button.dataset.id = node.id;
      button.type = "button";
      this.placeCard(button, this.positions.get(node.id));
      this.cards.set(node.id, button);
      button.title = node.path || node.qualified || node.name;
      if (node.kind === "file" && owner?.external) button.title = `外部文件 · ${button.title}`;
      if (node.kind === "function") button.title = node.qualified;
      if (column) button.title = `${column.label} · ${node.qualified || node.name}`;
      if (directlyHidden) button.title += " · 已隐藏";
      else if (hiddenContents.has(node.id)) button.title += " · 随所属块隐藏";
      if (block) {
        const type = node.kind === "folder" ? "文件夹" : "文件";
        const detail = `${block.external ? "外部" : ""}${type} · ${block.members.length} 个节点`;
        button.append(element("strong", "", node.name), element("small", "", detail));
      } else {
        const detail = subtitle(node);
        button.append(kindIcon(node.kind, node.subtype), element("strong", "", node.name),
          element("small", "", node.kind === "file" && owner?.external ? `外部文件 · ${detail}` : detail));
      }
      if (directlyHidden) {
        const badge = element("span", "hidden-badge", "隐藏");
        badge.setAttribute("aria-hidden", "true");
        button.append(badge);
      }
      button.addEventListener("click", () => this.onSelect(node.id));
      world.append(button);
      if (restoreFocus === node.id) refocus = button;
    }
    this.stage.append(world);
    this.world = world;
    this.select(selected);
    if (restoreCamera) {
      this.camera = { ...restoreCamera.camera };
      this.fitted = restoreCamera.fitted;
      if (this.fitted) this.fit();
      else this.paint();
    } else if (fit) this.fit();
    else if (needsInitialFrame) this.frame(selected);
    else if (keepCamera) {
      if (added.placements.size || related.changed) this.fitted = false;
      this.paint();
    }
    else if (this.fitted) this.fit();
    else this.paint();
    refocus?.focus({ preventScroll: true });
  }

  select(id, anchor = id, highlightAll = false) {
    const related = new Set(this.blocks.get(id)?.members);
    const selected = new Set([id, ...related]);
    const owner = this.owners?.get(id);
    if (owner) related.add(owner);
    for (const block of this.blocks.values()) block.surface.classList.toggle("selected", block.id === id || block.id === owner);
    for (const { source, target, kind, path, anchors } of this.lines || []) {
      const active = highlightAll || selected.has(source) || selected.has(target) || (anchors?.includes(anchor) ?? false);
      if (active) {
        related.add(source);
        related.add(target);
      }
      path.classList.toggle("highlighted", active);
      path.classList.toggle("muted", Boolean(id) && !active);
      const targetLayer = active ? this.wireActive : this.wireBase;
      if (path.parentNode !== targetLayer) targetLayer.append(path);
      const marker = id && !active ? (kind === "dynamic" ? "dynamic-muted" : "muted") : kind;
      path.setAttribute("marker-end", `url(#arrow-${marker})`);
    }
    for (const [key, card] of this.cards) {
      card.classList.toggle("selected", key === id);
      card.classList.toggle("related", key !== id && related.has(key));
      card.classList.toggle("muted", Boolean(id) && key !== id && !related.has(key));
      card.setAttribute("aria-pressed", String(key === id));
    }
  }

  placeCard(card, { x, y }) {
    card.style.left = `${x}px`;
    card.style.top = `${y}px`;
  }

  placeBlock(block) {
    const header = this.positions.get(block.id);
    block.surface.style.left = `${header.x - BLOCK_PADDING}px`;
    block.surface.style.top = `${header.y - BLOCK_PADDING}px`;
    block.surface.style.width = `${block.width}px`;
    block.surface.style.height = `${block.height}px`;
  }

  updateWires() {
    const points = [...this.displayed].map((id) => this.positions.get(id));
    let left = Math.min(...points.map(({ x }) => x));
    let top = Math.min(...points.map(({ y }) => y));
    let right = Math.max(...points.map(({ x }) => x)) + CARD_WIDTH;
    let bottom = Math.max(...points.map(({ y }) => y)) + CARD_HEIGHT;
    for (const block of this.blocks.values()) {
      const header = this.positions.get(block.id);
      left = Math.min(left, header.x - BLOCK_PADDING);
      top = Math.min(top, header.y - BLOCK_PADDING);
      right = Math.max(right, header.x - BLOCK_PADDING + block.width);
      bottom = Math.max(bottom, header.y - BLOCK_PADDING + block.height);
    }
    this.minimap?.setGraph({ bounds: { left, right, top, bottom }, positions: this.positions,
      blocks: this.blocks, nodes: this.displayNodes });
    const boxes = points.map((node) => ({
      node, left: node.x - 7, right: node.x + CARD_WIDTH + 7,
      top: node.y - 7, bottom: node.y + CARD_HEIGHT + 7,
    }));
    const ports = placePorts(this.positions, this.lines);
    for (const [index, edge] of this.lines.entries()) {
      const [start, end] = ports[index];
      const { d, points: route } = geometry(start, end, boxes, index);
      edge.path.setAttribute("d", d);
      for (const { y } of route) {
        top = Math.min(top, y);
        bottom = Math.max(bottom, y);
      }
    }
    this.bounds = { left, right, top, bottom };
  }

  snapshot() {
    return { camera: { ...this.camera }, fitted: this.fitted };
  }

  paint() {
    if (!this.world) return;
    const { x, y, scale } = this.camera;
    this.world.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
    const grid = 22;
    this.viewport.style.backgroundPosition = `${x % grid}px ${y % grid}px`;
    const label = `${Math.round(scale * 100)}%`;
    if (this.zoomLevel.textContent !== label) this.zoomLevel.textContent = label;
    this.updateMinimapCamera();
  }

  updateMinimapCamera() {
    this.minimap?.setCamera(this.camera, this.viewport.clientWidth, this.viewport.clientHeight);
  }

  fitScale() {
    const { left, right, top, bottom } = this.bounds;
    const width = right - left;
    const height = bottom - top + 2 * PADDING;
    return Math.min(1, (this.viewport.clientWidth - 2 * TOOL_CLEARANCE) / width, (this.viewport.clientHeight - 24) / height);
  }

  fit() {
    if (!this.world) return;
    const { left, right, top, bottom } = this.bounds;
    const x = (left + right) / 2;
    const y = (top + bottom) / 2;
    const scale = Math.max(.001, this.fitScale());
    this.fitted = true;
    this.camera = {
      x: this.viewport.clientWidth / 2 - x * scale,
      y: this.viewport.clientHeight / 2 - y * scale,
      scale,
    };
    this.paint();
  }

  frame(selected) {
    if (this.fitScale() >= .68) {
      this.fit();
      return;
    }
    const { left, top, bottom } = this.bounds;
    const scale = .85;
    this.fitted = false;
    this.camera = {
      x: TOOL_CLEARANCE - left * scale,
      y: (this.viewport.clientHeight - (top + bottom) * scale) / 2,
      scale,
    };
    if (this.positions.has(selected)) this.center(selected);
    else this.paint();
  }

  reveal(id) {
    const card = this.positions?.get(id);
    if (!card || this.fitted) return;
    const { x, y, scale } = this.camera;
    const left = x + card.x * scale;
    const top = y + card.y * scale;
    const right = left + CARD_WIDTH * scale;
    const bottom = top + CARD_HEIGHT * scale;
    const width = this.viewport.clientWidth;
    const height = this.viewport.clientHeight;
    if (left >= 0 && top >= 0 && right <= width && bottom <= height) return;
    this.center(id);
  }

  center(id) {
    const card = this.positions?.get(id);
    if (!card || !this.world) return;
    this.fitted = false;
    const { scale } = this.camera;
    this.camera.x = this.viewport.clientWidth / 2 - (card.x + CARD_WIDTH / 2) * scale;
    this.camera.y = this.viewport.clientHeight / 2 - (card.y + CARD_HEIGHT / 2) * scale;
    this.paint();
  }

  changeZoom(factor, anchorX = this.viewport.clientWidth / 2, anchorY = this.viewport.clientHeight / 2) {
    if (!this.world) return;
    if (factor === null) {
      this.fit();
      return;
    }
    const { x, y, scale } = this.camera;
    const minimum = Math.min(MIN_SCALE, scale);
    const next = Math.max(minimum, Math.min(MAX_SCALE, scale * factor));
    const ratio = next / scale;
    this.fitted = false;
    this.camera = {
      x: anchorX - (anchorX - x) * ratio,
      y: anchorY - (anchorY - y) * ratio,
      scale: next,
    };
    this.paint();
  }

  startPan(event) {
    if (!this.world || this.drag || (event.button !== 0 && event.button !== 1)) return;
    this.suppressClick = false;
    const card = event.button === 0 ? event.target.closest(".graph-node") : null;
    const { clientX: x, clientY: y, pointerId: id } = event;
    if (card) {
      card.setPointerCapture(id);
      const node = card.dataset.id;
      const block = this.blocks.get(node);
      const origins = [node, ...(block?.members || [])].map((key) => [key, this.positions.get(key)]);
      this.drag = { id, x, y, card, block, origins };
      return;
    }
    event.preventDefault();
    this.viewport.focus({ preventScroll: true });
    this.viewport.setPointerCapture(event.pointerId);
    this.drag = { id, x, y };
    this.viewport.classList.add("panning");
  }

  movePan(event) {
    if (this.drag?.id !== event.pointerId) return;
    const drag = this.drag;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 5) return;
    if (!drag.card) {
      drag.moved = true;
      this.pan(dx, dy);
      drag.x = event.clientX;
      drag.y = event.clientY;
      return;
    }
    if (!drag.moved) {
      drag.card.classList.add("dragging");
      drag.moved = true;
      this.fitted = false;
    }
    for (const [id, start] of drag.origins) {
      const position = { x: start.x + dx / this.camera.scale, y: start.y + dy / this.camera.scale };
      const parent = this.blocks.get(this.owners.get(id));
      if (parent && !drag.block) {
        const header = this.positions.get(parent.id);
        position.x = Math.max(header.x, Math.min(position.x, header.x + parent.width - CARD_WIDTH - 2 * BLOCK_PADDING));
        position.y = Math.max(header.y + CARD_HEIGHT + 8,
          Math.min(position.y, header.y + parent.height - CARD_HEIGHT - 2 * BLOCK_PADDING));
      }
      this.positions.set(id, position);
      this.customPositions.set(id, position);
      this.placeCard(this.cards.get(id), position);
    }
    if (drag.block) this.placeBlock(drag.block);
    this.updateWires();
  }

  endPan(event) {
    if (this.drag?.id !== event.pointerId) return;
    this.finishDrag();
  }

  finishDrag() {
    if (!this.drag) return;
    this.suppressClick = Boolean(this.drag.moved);
    this.drag.card?.classList.remove("dragging");
    this.drag = null;
    this.viewport.classList.remove("panning");
  }

  pan(x, y) {
    this.fitted = false;
    this.camera.x += x;
    this.camera.y += y;
    this.paint();
  }

  onKey(event) {
    if (!this.world || event.altKey || event.ctrlKey || event.metaKey) return;
    const amount = event.shiftKey ? 240 : 64;
    const offsets = {
      ArrowLeft: [amount, 0], ArrowRight: [-amount, 0],
      ArrowUp: [0, amount], ArrowDown: [0, -amount],
    };
    if (Object.hasOwn(offsets, event.key)) this.pan(...offsets[event.key]);
    else if (event.key === "+" || event.key === "=") this.changeZoom(1.25);
    else if (event.key === "-") this.changeZoom(.8);
    else if (event.key === "0" || event.key === "Home") this.fit();
    else return;
    event.preventDefault();
  }
}
