import assert from "node:assert/strict";
import test from "node:test";
import { Canvas } from "../codegraph/web/graph.js";
import { ROOT, addRelatedDependencies, focusedChart, directory, fileView, hiddenContents, hierarchy,
  omitHidden, overview, relatedDependencies, evidenceView } from "../codegraph/web/views.js";

const demo = "f:app/demo.py";
const bindings = "f:native/bindings.cpp";
const arithmetic = "f:native/arithmetic.cpp";
const header = "f:native/arithmetic.hpp";
const main = "main";
const increment = "increment";
const addOne = "add_one";

function file(id, parent) {
  return { id, kind: "file", file: id, parent, path: id.slice(2) };
}

function fn(id, owner) {
  return { id, kind: "function", parent: owner, file: owner };
}

const graph = {
  folders: [ROOT, "d:app", "d:native"].map((id) => ({ id, kind: "folder", parent: id === ROOT ? null : ROOT })),
  nodes: [file(demo, "d:app"), file(bindings, "d:native"), file(arithmetic, "d:native"), file(header, "d:native"),
    fn(main, demo), fn(increment, bindings), fn(addOne, arithmetic)],
  calls: [{ source: main, target: increment }, { source: increment, target: addOne }],
  imports: [{ source: bindings, target: header }],
};
const index = hierarchy(graph);
const filters = { calls: true, imports: true };

test("agent evidence preserves provider-to-consumer arrows and candidate status", () => {
  const evidence = evidenceView(index, main, [
    { source: increment, target: main, kind: "call", status: "resolved" },
    { source: addOne, target: increment, kind: "call", status: "candidate" },
    { source: header, target: bindings, kind: "import", status: "resolved" },
  ]);
  assert.deepEqual(evidence.edges, [
    { source: main, target: increment, calls: 1, dynamic: false },
    { source: increment, target: addOne, calls: 1, dynamic: true },
    { source: bindings, target: header, imports: 1, dynamic: false },
  ]);
  assert(evidence.blocks.some(({ id, members }) => id === bindings && members.includes(increment)));
});

test("agent evidence filters remove the selected relation kinds and their exclusive nodes", () => {
  const datum = { id: "value", kind: "data", file: demo };
  const scoped = hierarchy({ ...graph, nodes: [...graph.nodes, datum] });
  const edges = [
    { source: increment, target: main, kind: "call", status: "resolved" },
    { source: datum.id, target: main, kind: "read", status: "resolved" },
    { source: header, target: main, kind: "import", status: "resolved" },
  ];
  const dataOnly = evidenceView(scoped, main, edges, { data: true });
  assert.deepEqual(dataOnly.nodes.map(({ id }) => id), [main, datum.id]);
  assert.deepEqual(dataOnly.edges, [{ source: main, target: datum.id, read: 1, dynamic: false }]);
  const noEdges = evidenceView(scoped, main, edges, {});
  assert.deepEqual(noEdges.nodes.map(({ id }) => id), [main]);
  assert.deepEqual(noEdges.blocks, []);
});

test("incoming detours finish perpendicular to the card at separate ports", () => {
  const positions = new Map([[main, { x: 0, y: 70 }], ["obstacle", { x: 250, y: 65 }]]);
  const paths = [];
  const lines = [];
  for (let i = 0; i < 7; i += 1) {
    const source = `caller-${i}`;
    positions.set(source, { x: 520, y: i * 42 });
    lines.push({ source, target: main, path: { setAttribute: (_name, value) => paths.push(value) } });
  }
  Canvas.prototype.updateWires.call({ positions, lines, displayed: new Set(positions.keys()), blocks: new Map() });
  const ports = new Set();
  for (const path of paths) {
    const coordinates = path.match(/-?\d+(?:\.\d+)?/g).map(Number);
    const [controlX, controlY, endX, endY] = coordinates.slice(-4);
    assert.equal(endX, 186.5);
    assert.equal(controlY, endY);
    assert(controlX > endX);
    ports.add(endY);
  }
  assert.equal(ports.size, lines.length);
});

function detect(chart, id, openFile) {
  const edges = relatedDependencies(index, graph, index.nodes.get(id));
  return addRelatedDependencies(chart, index, new Map([[id, { edges, candidates: [] }]]), filters, openFile);
}

test("detecting cross-language calls groups each function into its own file", () => {
  const base = overview(index, graph, filters);
  const result = detect(base, bindings);
  const fileBlocks = new Map(result.blocks.map((block) => [block.id, block.members]));
  assert.deepEqual(fileBlocks.get(bindings), [increment]);
  assert.deepEqual(fileBlocks.get(arithmetic), [addOne]);
  assert.deepEqual(fileBlocks.get(demo), [main]);
  assert.equal(fileBlocks.has(header), false);
  assert.ok(result.edges.some((edge) => edge.source === increment && edge.target === addOne));
  assert.ok(result.edges.some((edge) => edge.source === bindings && edge.target === header));
  assert.deepEqual(base.nodes.map((node) => node.id), ["d:app", "d:native"]);
});

test("promoting a folder member to a file block gives it a single owner", () => {
  const base = directory(index, graph, "d:app", filters);
  assert.deepEqual(base.blocks.find((block) => block.id === "d:native").members, [bindings]);
  const result = detect(base, bindings);
  assert.deepEqual(result.blocks.find((block) => block.id === bindings).members, [increment]);
  assert.ok(result.blocks.every((block) => !block.members.includes(bindings)));
  assert.deepEqual(base.blocks.find((block) => block.id === "d:native").members, [bindings]);
});

test("functions from the open file remain free while detected external functions are grouped", () => {
  const base = fileView(index, graph, demo);
  const result = detect(base, increment, demo);
  assert.ok(result.nodes.some((node) => node.id === main));
  assert.ok(result.blocks.every((block) => !block.members.includes(main)));
  assert.deepEqual(result.blocks.find((block) => block.id === arithmetic).members, [addOne]);
});

test("an added file groups functions already visible in the call trace", () => {
  const trace = {
    nodes: [main, increment, addOne].map((id) => index.nodes.get(id)),
    edges: graph.calls.map((edge) => ({ ...edge, calls: 1 })),
  };
  const result = detect(trace, bindings);
  assert.deepEqual(result.blocks.find((block) => block.id === bindings).members, [increment]);
  assert.equal(result.edges.length, 1);
  assert.equal(result.edges[0].imports, 1);
});

test("focus shows one-hop relationships and only the necessary file headers", () => {
  const isolated = fn("isolated", bindings);
  const snapshot = { ...graph, nodes: [...graph.nodes, isolated] };
  const tree = hierarchy(snapshot);
  const chart = { nodes: [...snapshot.nodes], edges: graph.calls, blocks: [{ id: bindings, members: [increment, isolated.id] }] };
  const focus = focusedChart(chart, addOne, tree);
  assert.deepEqual(new Set(focus.nodes.map(({ id }) => id)), new Set([addOne, increment, bindings]));
  assert.deepEqual(focus.blocks, [{ id: bindings, members: [increment] }]);
  assert.deepEqual(focus.edges, [graph.calls[1]]);
  assert.deepEqual(new Set(focusedChart(chart, isolated.id, tree).nodes.map(({ id }) => id)),
    new Set([isolated.id, bindings]));
  assert.ok(focusedChart(chart, bindings, tree).nodes.some(({ id }) => id === isolated.id));
  const triangle = { ...chart, edges: [...chart.edges, { source: main, target: addOne }] };
  assert.deepEqual(focusedChart(triangle, increment, tree).edges, graph.calls);
});

test("dynamic candidates can add focus paths, and data links survive a disabled call filter", () => {
  const state = { id: "state", kind: "data", parent: demo, file: demo };
  const snapshot = { ...graph, nodes: [...graph.nodes, state],
    dataRelations: [{ source: "state", target: main, evidenceNode: main, kind: "write" },
      { source: increment, target: "state", evidenceNode: increment, kind: "read" }] };
  const tree = hierarchy(snapshot);
  const dataOnly = fileView(tree, snapshot, demo, { calls: false, data: true });
  const focus = focusedChart(dataOnly, "state", tree);
  assert.deepEqual(new Set(focus.nodes.map(({ id }) => id)), new Set(["state", main, increment, bindings]));
  assert.ok(overview(tree, snapshot, { calls: false, imports: false, data: true }).nodes.includes(state));
  const dynamic = { ...snapshot, calls: [{ source: main, target: addOne, dynamic: true }] };
  const dynamicView = fileView(tree, dynamic, demo, { calls: true, data: true });
  assert.ok(!focusedChart(dynamicView, "state", tree).nodes.some(({ id }) => id === addOne));
  assert.ok(focusedChart(dynamicView, main, tree).nodes.some(({ id }) => id === addOne));
});

test("reselecting a card keeps unrelated wires muted", () => {
  function wire(source, target) {
    const classes = new Set();
    const path = {
      classList: {
        toggle(name, force = !classes.has(name)) {
          if (force) classes.add(name);
          else classes.delete(name);
        },
      },
      setAttribute() {},
    };
    return { source, target, path, classes };
  }
  function layer() {
    return { append(path) { path.parentNode = this; } };
  }
  const connected = wire("file", "caller");
  const unrelated = wire("another", "other-caller");
  const canvas = { blocks: new Map(), cards: new Map(), lines: [connected, unrelated],
    wireBase: layer(), wireActive: layer() };

  for (let click = 0; click < 2; click += 1) {
    Canvas.prototype.select.call(canvas, "file");
    assert.deepEqual(connected.classes, new Set(["highlighted"]));
    assert.deepEqual(unrelated.classes, new Set(["muted"]));
  }
});

test("hiding a node removes incident edges without removing the rest of its block", () => {
  const base = fileView(index, graph, demo);
  const marks = new Set([increment]);
  const visible = omitHidden(base, hiddenContents(index, marks));
  assert.deepEqual(visible.nodes.map(({ id }) => id), [main, bindings]);
  assert.deepEqual(visible.blocks[0].members, []);
  assert.deepEqual(visible.edges, []);
  assert.ok(base.nodes.some(({ id }) => id === increment));
  assert.equal(base.edges.length, 1);
});

test("hiding a block includes descendants and prevents focus paths through hidden nodes", () => {
  const base = directory(index, graph, "d:native", filters);
  const marks = new Set([bindings, increment]);
  assert.deepEqual(hiddenContents(index, marks), new Set([bindings, increment]));
  const visible = omitHidden(base, hiddenContents(index, marks));
  assert.ok(visible.nodes.every(({ id }) => id !== bindings && id !== increment));
  assert.ok(visible.blocks.every(({ id }) => id !== bindings));
  assert.ok(!focusedChart(visible, addOne, index).nodes.some(({ id }) => id === demo));
  marks.delete(bindings);
  assert.deepEqual(hiddenContents(index, marks), new Set([increment]));
  assert.ok(omitHidden(base, hiddenContents(index, marks)).nodes.some(({ id }) => id === bindings));
});

test("frontend references and requests can be shown independently of calls", () => {
  const client = { ...file("f:ui/page.ts", "d:app"), language: "typescript" };
  const request = { ...fn("load", client.id), language: "typescript" };
  const type = { ...fn("Result", client.id), language: "typescript", kind: "type" };
  const snapshot = { ...graph, nodes: [...graph.nodes, client, request, type],
    references: [{ source: request.id, target: type.id }],
    requests: [{ source: request.id, target: increment }] };
  const tree = hierarchy(snapshot);
  const chart = fileView(tree, snapshot, client.id, { references: true, requests: true });
  assert.ok(chart.nodes.includes(type));
  assert.ok(chart.edges.some((edge) => edge.references === 1 && edge.target === type.id));
  assert.ok(chart.edges.some((edge) => edge.requests === 1 && edge.target === increment));
  assert.deepEqual(chart.blocks.find((block) => block.id === bindings).members, [increment]);
  assert.deepEqual(fileView(tree, snapshot, client.id, {}).edges, []);
});

test("page routes and JSX component relations form an independent canvas layer", () => {
  const route = { ...fn("route", demo), language: "typescript", kind: "route" };
  const snapshot = { ...graph, nodes: [...graph.nodes, route], framework: [{ kind: "route", source: route.id, target: main }] };
  const tree = hierarchy(snapshot);
  const chart = fileView(tree, snapshot, demo, { framework: true });
  assert.ok(chart.nodes.includes(route));
  assert.ok(chart.edges.some((edge) => edge.framework === 1 && edge.source === route.id && edge.target === main));
  assert.deepEqual(fileView(tree, snapshot, demo, { framework: false }).edges, []);
});

test("a Python file shows its external SQL query and the table read by that query", () => {
  const sql = { ...file("f:native/read.sql", "d:native"), language: "sql" };
  const query = { ...fn("q:lookup", sql.id), kind: "query", language: "sql" };
  const table = { ...fn("data:orders", sql.id), kind: "data", language: "sql" };
  const snapshot = { ...graph, nodes: [...graph.nodes, sql, query, table],
    calls: [{ source: main, target: query.id }],
    dataRelations: [{ kind: "read", source: query.id, target: table.id, evidenceNode: query.id }] };
  const tree = hierarchy(snapshot);
  const chart = fileView(tree, snapshot, demo, { calls: true, data: true });
  assert.deepEqual(chart.blocks.find((block) => block.id === sql.id).members, [query.id, table.id]);
  assert.ok(chart.edges.some(({ source, target, read }) => source === query.id && target === table.id && read === 1));
  assert.ok(!fileView(tree, snapshot, demo, { calls: true, data: false }).nodes.includes(table));
});

test("column lineage is shown separately and candidate query cards require dynamic mode", () => {
  const query = { ...fn("q:compute", demo), kind: "query" };
  const tentative = { ...fn("q:candidate", demo), kind: "query", dynamic: true };
  const input = { ...fn("data:amount", demo), kind: "data" };
  const output = { ...fn("data:total", demo), kind: "data" };
  const snapshot = { ...graph, nodes: [...graph.nodes, query, tentative, input, output],
    columnRelations: [{ kind: "lineage", source: output.id, target: input.id, evidenceNode: query.id }] };
  const tree = hierarchy(snapshot);
  const staticView = fileView(tree, snapshot, demo, { columns: true });
  assert.ok(staticView.nodes.includes(input));
  assert.ok(staticView.nodes.includes(output));
  assert.ok(!staticView.nodes.includes(tentative));
  assert.ok(staticView.edges.some((edge) => edge.lineage === 1));
  const dynamicView = fileView(tree, snapshot, demo, { dynamic: true });
  assert.ok(dynamicView.nodes.includes(tentative));
  assert.ok(!dynamicView.nodes.includes(output));
});
