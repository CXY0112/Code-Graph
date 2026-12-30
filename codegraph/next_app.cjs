// Static React and Next.js App Router conventions. No project modules are loaded.
const { posix: path } = require("node:path");
const ts = require("typescript");

const METHODS = new Set(["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]);
const ROOTED = /^\/(?!\/)/;

function member(object, name) {
  return object?.properties?.find((item) => item.name?.getText().replace(/^['"]|['"]$/g, "") === name);
}

function nextConfig(file) {
  const bindings = new Map();
  let exported;
  for (const node of file.statements) {
    if (ts.isVariableStatement(node)) {
      for (const variable of node.declarationList.declarations) {
        if (ts.isIdentifier(variable.name)) bindings.set(variable.name.text, variable.initializer);
      }
    }
    if (ts.isExportAssignment(node) && !node.isExportEquals) exported = node.expression;
    if (ts.isExpressionStatement(node) && ts.isBinaryExpression(node.expression)
      && node.expression.left.getText() === "module.exports") exported = node.expression.right;
  }

  function constant(node, seen = new Set()) {
    if (!node || seen.has(node)) return undefined;
    seen = new Set([...seen, node]);
    if (ts.isStringLiteralLike(node)) return node.text;
    if (ts.isObjectLiteralExpression(node)) return node;
    if (ts.isIdentifier(node)) return constant(bindings.get(node.text), seen);
    if (ts.isParenthesizedExpression(node) || ts.isAsExpression(node) || ts.isSatisfiesExpression(node)) {
      return constant(node.expression, seen);
    }
    if (ts.isBinaryExpression(node)) {
      const left = constant(node.left, seen);
      if (node.operatorToken.kind === ts.SyntaxKind.BarBarToken && typeof left === "string") {
        return left || constant(node.right, seen);
      }
    }
    if (ts.isTemplateExpression(node)) {
      let text = node.head.text;
      for (const [index, part] of node.templateSpans.entries()) {
        const value = constant(part.expression, seen);
        if (typeof value === "string") text += value;
        else if (index === 0 && !text && ts.isIdentifier(part.expression)) text = "{origin}";
        else return undefined;
        text += part.literal.text;
      }
      return text;
    }
    return undefined;
  }

  const config = constant(exported);
  const rawBase = constant(member(config, "basePath")?.initializer);
  const basePath = typeof rawBase === "string" && ROOTED.test(rawBase) ? rawBase.replace(/\/$/, "") : "";
  const fn = member(config, "rewrites");
  const returned = fn && (fn.body || fn.initializer?.body);
  const expression = returned && (ts.isBlock(returned)
    ? returned.statements.find(ts.isReturnStatement)?.expression : returned);
  const items = expression && ts.isArrayLiteralExpression(expression) ? expression.elements : [];
  const rewrites = [];
  for (const item of items) {
    const source = constant(member(item, "source")?.initializer);
    const destination = constant(member(item, "destination")?.initializer);
    if (typeof source !== "string" || typeof destination !== "string" || !ROOTED.test(source)
      || member(item, "has") || member(item, "missing")) continue;
    const prefix = member(item, "basePath")?.initializer?.kind === ts.SyntaxKind.FalseKeyword ? "" : basePath;
    const target = destination.replace(/^\{origin\}|^https?:\/\/(?:localhost|127\.0\.0\.1)(?::\d+)?(?=\/)/, "");
    if (ROOTED.test(target)) rewrites.push({ source: prefix + source, target: prefix + target, location: item });
  }
  return { basePath, rewrites };
}

function routeFor(relative) {
  const segments = relative.split("/").slice(0, -1);
  if (segments.some((item) => item.startsWith("@") || item.startsWith("_") || /^\(\.{1,3}\)/.test(item))) return null;
  return "/" + segments.filter((item) => !/^\([^/]+\)$/.test(item)).join("/");
}

function functionBody(node) {
  return node && (ts.isArrowFunction(node) || ts.isFunctionExpression(node) || ts.isFunctionDeclaration(node));
}

function eventTarget(expression) {
  if (!functionBody(expression)) return expression;
  const body = expression.body;
  if (!body) return undefined;
  const stmt = ts.isBlock(body) && body.statements.length === 1 ? body.statements[0] : undefined;
  const value = stmt && (ts.isExpressionStatement(stmt) || ts.isReturnStatement(stmt)) ? stmt.expression : body;
  const invocation = value && ts.isAwaitExpression(value) ? value.expression : value;
  return invocation && ts.isCallExpression(invocation) ? invocation.expression : undefined;
}

function createFramework({ configs, programs, graph, names, canonical, span, resolved, resolveSymbol }) {
  const packages = new Map();
  for (const [file, text] of Object.entries(configs)) {
    if (path.basename(file) !== "package.json") continue;
    try {
      const { dependencies, devDependencies, peerDependencies } = JSON.parse(text);
      const modules = { ...dependencies, ...devDependencies, ...peerDependencies };
      packages.set(path.dirname(file), { next: Boolean(modules.next), react: Boolean(modules.react || modules.next) });
    } catch {
      // File structure remains available when metadata is invalid.
    }
  }
  function packageFor(file) {
    let folder = path.dirname(file);
    while (folder !== "." && !packages.has(folder)) folder = path.dirname(folder);
    return packages.has(folder) ? folder : undefined;
  }
  const roots = new Map();
  const applications = new Map();
  const entries = programs.flatMap(({ checker, entries }) => entries.map((entry) => ({ ...entry, checker })));
  for (const entry of entries) {
    const name = entry.root.qualified;
    const pkg = packageFor(name);
    if (pkg === undefined) continue;
    if (!roots.has(pkg)) roots.set(pkg, { layouts: new Map(), pages: new Map(), basePath: "" });
    const app = roots.get(pkg);
    applications.set(canonical(entry.file.fileName), { ...packages.get(pkg), app, pkg });
    if (!packages.get(pkg).next) continue;
    if (/^next\.config\.[cm]?[jt]s$/.test(path.relative(pkg, name))) {
      const config = nextConfig(entry.file);
      app.basePath = config.basePath;
      for (const { source, target, location } of config.rewrites) {
        graph.rewrites.push({ application: pkg, source, target, node: entry.root.id, ...span(entry.file, location) });
      }
    }
    if (path.relative(pkg, name).startsWith("app/")) app.appDir = "app";
    else if (!app.appDir && path.relative(pkg, name).startsWith("src/app/")) app.appDir = "src/app";
  }

  function frameworkEdge(kind, source, target, file, location, label, evidenceNode = source) {
    graph.framework.push({ kind, source, target, evidenceNode, label, ...span(file, location), analyzer: kind === "route" ? "next" : "react" });
  }

  const pages = [];
  const symbols = new Map(graph.symbols.map((symbol) => [symbol.id, symbol]));
  for (const { file, root, checker } of entries) {
    const project = applications.get(canonical(file.fileName));
    if (!project?.next || !project.app.appDir) continue;
    const { app, pkg } = project;
    const relative = path.relative(path.join(pkg, app.appDir), root.qualified);
    const kind = /^(page|layout|route)\.[jt]sx?$/.exec(path.basename(relative))?.[1];
    if (!kind || relative.startsWith("../")) continue;
    const route = routeFor(relative);
    if (route === null) continue;
    const module = checker.getSymbolAtLocation(file);
    if (!module) continue;
    for (const exported of checker.getExportsOfModule(module)) {
      const name = exported.getName();
      const target = resolveSymbol(checker, exported);
      if (!target) continue;
      if (kind === "route" && METHODS.has(name)) {
        const position = exported.declarations?.find((node) => node.getSourceFile() === file);
        const location = position ? span(file, position) : { line: 1, column: 0, endLine: 1, endColumn: 0 };
        graph.handlers.push({ application: pkg, method: name, path: app.basePath + route, target, node: root.id, ...location });
        symbols.get(target).frameworkRole = "handler";
      }
      if (kind !== "route" && name === "default") {
        const position = exported.declarations?.find((node) => node.getSourceFile() === file) || file.statements[0];
        const entry = { root, file, position, target, app, folder: path.dirname(relative), route };
        symbols.get(target).frameworkRole = kind;
        if (kind === "layout") app.layouts.set(entry.folder, entry);
        else pages.push(entry);
      }
    }
  }
  for (const entry of pages) {
    const { root, file, position, target, app, route } = entry;
    const location = span(file, position);
    const id = `route:${root.qualified}`;
    const url = app.basePath + route;
    const item = { id, kind: "route", name: url, qualified: url, path: root.qualified,
      line: location.line, end: location.endLine, parent: root.id, frameworkRole: "route" };
    graph.symbols.push(item);
    graph.entries.push({ id, label: url, reason: "Next.js App Router" });
    if (app.pages.has(url)) app.pages.set(url, null);
    else app.pages.set(url, id);
    frameworkEdge("route", id, target, file, position, "页面组件", id);
    for (let folder = entry.folder; ; folder = path.dirname(folder)) {
      const layout = app.layouts.get(folder);
      if (layout) frameworkEdge("route", id, layout.target, layout.file, layout.position, "页面布局", layout.root.id);
      if (folder === ".") break;
    }
  }

  function nextLink(checker, tag) {
    if (!ts.isIdentifier(tag)) return false;
    return (checker.getSymbolAtLocation(tag)?.declarations || []).some((node) =>
      ts.isImportClause(node) && node.parent.moduleSpecifier.text === "next/link");
  }

  return {
    application(file) { return applications.get(canonical(file.fileName))?.pkg; },
    isNext(file) { return Boolean(applications.get(canonical(file.fileName))?.next); },
    basePath(file) { return applications.get(canonical(file.fileName))?.app.basePath || ""; },
    observe(node, owner, file, checker) {
      const project = applications.get(canonical(file.fileName));
      if (!project?.react || graph.framework.length >= 30000) return;
      if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
        const tag = node.tagName;
        const name = ts.isPropertyAccessExpression(tag) ? tag.name : tag;
        const target = resolved(checker, name);
        if (target && target !== owner.id) {
          const definition = symbols.get(target);
          if (definition && !definition.frameworkRole) definition.frameworkRole = "component";
          frameworkEdge("render", owner.id, target, file, tag, `<${tag.getText()}>`);
        }
        if (project.next && nextLink(checker, tag)) {
          const href = node.attributes.properties.find((item) => ts.isJsxAttribute(item) && item.name.getText() === "href");
          const value = href?.initializer;
          const expression = value && ts.isJsxExpression(value) ? value.expression : value;
          const url = expression && ts.isStringLiteralLike(expression) ? expression.text.split(/[?#]/, 1)[0] : "";
          const destination = project.app.pages.get(project.app.basePath + url);
          if (destination) frameworkEdge("route", owner.id, destination, file, href, "页面跳转");
        }
      }
      if (ts.isJsxAttribute(node) && /^on[A-Z]/.test(node.name.getText()) && node.initializer && ts.isJsxExpression(node.initializer)) {
        const expression = eventTarget(node.initializer.expression);
        const name = expression && ts.isPropertyAccessExpression(expression) ? expression.name : expression;
        const target = name && resolved(checker, name);
        if (target && target !== owner.id) frameworkEdge("event", owner.id, target, file, node, node.name.getText());
      }
    },
  };
}

module.exports = { createFramework };
