// Read the indexed source snapshot through a virtual CompilerHost.
const fs = require("node:fs");
const { posix: path } = require("node:path");
const ts = require("typescript");
const { nativeResolver } = require("./typescript_native.cjs");
const { createFramework } = require("./next_app.cjs");
const { requestFlow } = require("./request_flow.cjs");

const ROOT = "/project";
const LIMIT = 30000;
const { documents, configs, nativeBindings } = JSON.parse(fs.readFileSync(0, "utf8"));
const absolute = (name) => path.resolve(ROOT, name);
const canonical = (name) => ts.sys.useCaseSensitiveFileNames ? absolute(name) : absolute(name).toLowerCase();
const names = new Map(Object.keys(documents).map((name) => [canonical(name), name]));
const texts = new Map(Object.entries({ ...documents, ...configs }).map(([name, text]) => [canonical(name), text]));
const directories = new Set(["/"]);
for (const name of texts.keys()) {
  for (let folder = path.dirname(name); !directories.has(folder); folder = path.dirname(folder)) {
    directories.add(folder);
  }
}

const defaults = {
  allowJs: true, noEmit: true, noLib: true, types: [],
  target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler,
  jsx: ts.JsxEmit.Preserve,
};
const host = {
  getCurrentDirectory: () => ROOT,
  getCanonicalFileName: canonical,
  useCaseSensitiveFileNames: () => ts.sys.useCaseSensitiveFileNames,
  getNewLine: () => "\n",
  getDefaultLibFileName: () => "lib.d.ts",
  fileExists: (name) => texts.has(canonical(name)),
  readFile: (name) => texts.get(canonical(name)),
  directoryExists: (name) => directories.has(canonical(name)),
  readDirectory: () => [],
  writeFile: () => {},
  getSourceFile(name, version) {
    const text = this.readFile(name);
    return text === undefined ? undefined : ts.createSourceFile(name, text, version, true);
  },
};

const configsByFolder = new Map();
for (const name of Object.keys(configs)) {
  const file = path.basename(name);
  const folder = path.dirname(name);
  if (file === "tsconfig.json" || (file === "jsconfig.json" && !configsByFolder.has(folder))) {
    configsByFolder.set(folder, name);
  }
}
const projects = new Map();
for (const name of names.values()) {
  let folder = path.dirname(name);
  while (folder !== "." && !configsByFolder.has(folder)) folder = path.dirname(folder);
  const config = configsByFolder.get(folder) || "";
  if (!projects.has(config)) projects.set(config, []);
  projects.get(config).push(absolute(name));
}

const graph = { version: ts.version, symbols: [], calls: [], imports: [], references: [], requests: [], framework: [], nativeCalls: [],
  handlers: [], rewrites: [], entries: [], errors: {} };
const programs = [];
const declarations = new Map();

function span(file, syntax) {
  const point = (position) => {
    const { line, character } = file.getLineAndCharacterOfPosition(position);
    return [line + 1, Buffer.byteLength(file.text.slice(position - character, position), "utf8")];
  };
  const [line, column] = point(syntax.getStart(file));
  const [endLine, endColumn] = point(syntax.end);
  return { line, column, endLine, endColumn };
}

const identifier = (node) => node && ts.isIdentifier(node);
const literal = (node) => node && ts.isStringLiteralLike(node) ? node.text : undefined;
const callable = (node) => node && (ts.isArrowFunction(node) || ts.isFunctionExpression(node));
const keyOf = (node) => `${canonical(node.getSourceFile().fileName)}:${node.getStart()}`;

function definition(node, owner) {
  if ((ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node)) && node.body) {
    return [node.name?.getText() || "default", "function", node];
  }
  if (ts.isClassDeclaration(node)) return [node.name?.text || "default", "class", node];
  if (ts.isInterfaceDeclaration(node) || ts.isTypeAliasDeclaration(node) || ts.isEnumDeclaration(node)) {
    return [node.name.text, "type", node];
  }
  if ((ts.isVariableDeclaration(node) || ts.isPropertyDeclaration(node)) && identifier(node.name)) {
    if (callable(node.initializer)) return [node.name.text, "function", node.initializer];
    if (owner.kind !== "function") return [node.name.text, "variable", node];
  }
  return null;
}

for (const [config, files] of projects) {
  const configured = config ? ts.getParsedCommandLineOfConfigFile(absolute(config), {}, {
    ...host, useCaseSensitiveFileNames: ts.sys.useCaseSensitiveFileNames, onUnRecoverableConfigFileDiagnostic() {},
  })?.options : {};
  const options = { ...defaults, ...configured, allowJs: true, noEmit: true, noLib: true, types: [],
    plugins: [], incremental: false, jsx: ts.JsxEmit.Preserve };
  const program = ts.createProgram(files, options, host);
  const checker = program.getTypeChecker();
  const entries = [];
  programs.push({ checker, options, entries });
  for (const filename of files) {
    const file = program.getSourceFile(filename);
    if (!file) continue;
    const name = names.get(canonical(filename));
    const root = { id: `f:${name}`, kind: "file", qualified: name };
    const diagnostic = program.getSyntacticDiagnostics(file)[0];
    if (diagnostic) graph.errors[name] = ts.flattenDiagnosticMessageText(diagnostic.messageText, " ");
    const owners = new WeakMap();
    const visit = (node, owner) => {
      if (graph.symbols.length < LIMIT) {
        const symbol = definition(node, owner);
        if (symbol) {
          const [namePart, kind, body] = symbol;
          const { line, column, endLine } = span(file, node);
          const signature = kind === "function"
            ? `${namePart}(${body.parameters.map((parameter) => parameter.getText()).join(", ")})` : "";
          const item = { id: `js:${name}:${line}:${column}`, kind, name: namePart, path: name, line, end: endLine,
            qualified: `${owner.qualified}::${namePart}`, parent: owner.id, signature };
          graph.symbols.push(item);
          declarations.set(keyOf(node), item);
          owners.set(node, item);
          owner = item;
        }
      }
      ts.forEachChild(node, (child) => visit(child, owner));
    };
    visit(file, root);
    entries.push({ file, root, owners });
  }
}

function site(file, node, owner, target, label) {
  return { source: owner.id, target, label, ...span(file, node), analyzer: "typescript" };
}

function resolved(checker, location) {
  return resolveSymbol(checker, checker.getSymbolAtLocation(location));
}

function resolveSymbol(checker, symbol) {
  if (symbol && (symbol.flags & ts.SymbolFlags.Alias)) symbol = checker.getAliasedSymbol(symbol);
  const matches = new Set((symbol?.declarations || []).map((node) => declarations.get(keyOf(node))?.id).filter(Boolean));
  return matches.size === 1 ? matches.values().next().value : undefined;
}

function localModule(file, expression, options) {
  const name = literal(expression);
  if (name === undefined) return undefined;
  const { resolvedModule } = ts.resolveModuleName(name, file.fileName, options, host);
  const target = resolvedModule && names.get(canonical(resolvedModule.resolvedFileName));
  return target && `f:${target}`;
}

function unshadowed(checker, expression, name) {
  return identifier(expression) && expression.text === name && !checker.getSymbolAtLocation(expression)?.declarations?.length;
}

const framework = createFramework({ configs, programs, graph, canonical, span, resolved, resolveSymbol });
const requests = requestFlow(graph, framework, site, unshadowed);
for (const { checker, options, entries } of programs) {
  const native = nativeBindings ? nativeResolver(checker, entries) : null;
  for (const { file, root, owners } of entries) {
    const callTargets = new WeakSet();
    const walk = (node, owner, scope) => {
      owner = owners.get(node) || owner;
      if (ts.isFunctionLike(node)) scope = node;
      framework.observe(node, owner, file, checker);

      let imported;
      if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) imported = node.moduleSpecifier;
      if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword
        || unshadowed(checker, node.expression, "require"))) imported = node.arguments[0];
      if (imported && graph.imports.length < LIMIT) {
        const target = localModule(file, imported, options);
        if (target && target !== root.id) graph.imports.push(site(file, imported, root, target, literal(imported)));
      }

      if (ts.isCallExpression(node) || ts.isNewExpression(node)) {
        const callee = ts.isPropertyAccessExpression(node.expression) ? node.expression.name : node.expression;
        const target = resolved(checker, callee);
        if (target && graph.calls.length < LIMIT) {
          graph.calls.push(site(file, node, owner, target, node.expression.getText(file).slice(0, 160)));
          callTargets.add(callee);
        } else if (native && graph.nativeCalls.length < LIMIT) {
          const binding = native(node);
          if (binding) graph.nativeCalls.push({ ...site(file, node, owner, null, node.expression.getText(file).slice(0, 160)), ...binding });
        }
        if (ts.isCallExpression(node)) requests.observe(file, node, owner, scope, checker, target);
      }

      if (identifier(node) && !ts.isDeclarationName(node) && !callTargets.has(node)
        && !ts.isImportClause(node.parent) && !ts.isImportSpecifier(node.parent)
        && graph.references.length < LIMIT) {
        const target = resolved(checker, node);
        if (target && target !== owner.id) graph.references.push(site(file, node, owner, target, node.text));
      }
      ts.forEachChild(node, (child) => walk(child, owner, scope));
    };
    walk(file, root, undefined);
  }
}

requests.finish();

graph.limited = [graph.symbols, graph.calls, graph.imports, graph.references, graph.framework]
  .some((items) => items.length >= LIMIT);
process.stdout.write(JSON.stringify(graph));
