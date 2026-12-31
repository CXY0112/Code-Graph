import assert from "node:assert/strict";
import test from "node:test";
import { Canvas } from "../codegraph/web/graph.js";
import { ROOT, addRelatedDependencies, connectedChart, directory, fileView, hiddenContents, hierarchy,
  omitHidden, overview, relatedDependencies } from "../codegraph/web/views.js";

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

test("focus follows dependencies in both directions without expanding the rest of a file block", () => {
  const isolated = fn("isolated", bindings);
  const snapshot = { ...graph, nodes: [...graph.nodes, isolated] };
  const tree = hierarchy(snapshot);
  const chart = { nodes: [...snapshot.nodes], edges: graph.calls, blocks: [{ id: bindings, members: [increment, isolated.id] }] };
  const focus = connectedChart(chart, addOne, tree);
  assert.deepEqual(focus.connected, new Set([addOne, increment, main]));
  assert.ok(focus.visible.has(bindings));
  assert.ok(!focus.visible.has(isolated.id));
  assert.deepEqual(connectedChart(chart, isolated.id, tree).visible, new Set([isolated.id, bindings]));
  assert.ok(connectedChart(chart, bindings, tree).connected.has(isolated.id));
});

test("dynamic candidates can add focus paths, and data links survive a disabled call filter", () => {
  const state = { id: "state", kind: "data", parent: demo, file: demo };
  const snapshot = { ...graph, nodes: [...graph.nodes, state],
    dataRelations: [{ source: "state", target: main, evidenceNode: main, kind: "write" },
      { source: increment, target: "state", evidenceNode: increment, kind: "read" }] };
  const tree = hierarchy(snapshot);
  const dataOnly = fileView(tree, snapshot, demo, { calls: false, data: true });
  const focus = connectedChart(dataOnly, "state", tree);
  assert.deepEqual(focus.connected, new Set(["state", main, increment]));
  assert.ok(focus.visible.has(bindings));
  assert.ok(overview(tree, snapshot, { calls: false, imports: false, data: true }).nodes.includes(state));
  const dynamic = { ...snapshot, calls: [{ source: main, target: addOne, dynamic: true }] };
  const dynamicView = fileView(tree, dynamic, demo, { calls: true, data: true });
  assert.ok(connectedChart(dynamicView, "state", tree).connected.has(addOne));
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
  assert.ok(!connectedChart(visible, addOne, index).visible.has(demo));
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
