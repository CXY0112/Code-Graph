const ts = require("typescript");

const BUDGET = 80;
const nativeFile = /(?:^|[/\\])([^/\\]+)\.node$/i;
const barePackage = /^(?:@[\w.-]+\/)?[\w.-]+$/;

function peel(node) {
  while (node && (ts.isParenthesizedExpression(node) || ts.isAsExpression(node) || ts.isNonNullExpression(node)
    || ts.isTypeAssertionExpression(node) || ts.isSatisfiesExpression(node) || ts.isAwaitExpression(node))) node = node.expression;
  return node;
}

function member(node) {
  if (ts.isPropertyAccessExpression(node)) return [node.expression, node.name.text];
  if (ts.isElementAccessExpression(node) && ts.isStringLiteralLike(node.argumentExpression)) {
    return [node.expression, node.argumentExpression.text];
  }
  return [];
}

function imported(symbol) {
  const declaration = symbol?.declarations?.[0];
  if (!declaration) return [];
  let clause;
  let name;
  if (ts.isImportSpecifier(declaration) && !declaration.isTypeOnly) {
    clause = declaration.parent.parent;
    name = (declaration.propertyName || declaration.name).text;
  } else if (ts.isNamespaceImport(declaration) || ts.isImportClause(declaration)) {
    clause = ts.isImportClause(declaration) ? declaration : declaration.parent;
  }
  if (!clause || clause.isTypeOnly || !ts.isStringLiteralLike(clause.parent.moduleSpecifier)) return [];
  return [clause.parent.moduleSpecifier.text, name];
}

function nativeResolver(checker, entries) {
  const assignments = new Map();
  const symbol = (node) => checker.getSymbolAtLocation(node);

  function collect(node) {
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken && ts.isIdentifier(node.left)) {
      const key = symbol(node.left);
      if (key) {
        const values = assignments.get(key) || [];
        values.push(node.right);
        assignments.set(key, values);
      }
    }
    ts.forEachChild(node, collect);
  }
  for (const { file } of entries) collect(file);

  function values(key) {
    const declaration = key?.valueDeclaration;
    if (!declaration || !ts.isVariableDeclaration(declaration)) return [];
    const initial = declaration.initializer;
    return [...(initial ? [initial] : []), ...(assignments.get(key) || [])];
  }

  function builtin(node, module, names) {
    if (!node) return false;
    if (ts.isIdentifier(node)) {
      const [from, name] = imported(symbol(node));
      return (from === module || from === `node:${module}`) && names.includes(name);
    }
    const [base, name] = member(node);
    if (!base || !ts.isIdentifier(base)) return false;
    const [from, importedName] = imported(symbol(base));
    return !importedName && (from === module || from === `node:${module}`) && names.includes(name);
  }

  function requireFunction(expression) {
    const node = peel(expression);
    if (ts.isCallExpression(node)) return builtin(node.expression, "module", ["createRequire"]);
    if (!ts.isIdentifier(node)) return false;
    const key = symbol(node);
    if (node.text === "require" && !key?.declarations?.length) return true;
    const candidates = values(key);
    const initial = peel(candidates[0]);
    return candidates.length === 1 && ts.isCallExpression(initial) && builtin(initial.expression, "module", ["createRequire"]);
  }

  function paths(expression, seen, budget) {
    const node = peel(expression);
    if (!node || seen.has(node) || --budget.left < 0) return [];
    const next = new Set([...seen, node]);
    if (ts.isStringLiteralLike(node)) return [node.text];
    if (ts.isIdentifier(node)) return values(symbol(node)).flatMap((value) => paths(value, next, budget));
    if (ts.isArrayLiteralExpression(node)) return node.elements.flatMap((value) => paths(value, next, budget));
    if (ts.isCallExpression(node)) {
      if (builtin(node.expression, "path", ["join", "resolve"])) return paths(node.arguments.at(-1), next, budget);
      const [base, name] = member(node.expression);
      if (name === "find" || name === "at") return paths(base, next, budget);
    }
    return [];
  }

  function fromModule(name) {
    const artifact = nativeFile.exec(name)?.[1];
    if (artifact) return [{ module: artifact, members: [] }];
    return barePackage.test(name) && !name.startsWith(".") ? [{ module: name, members: [] }] : [];
  }

  function returns(declaration) {
    const body = declaration?.body;
    if (!body) return [];
    if (!ts.isBlock(body)) return [body];
    const found = [];
    const walk = (node) => {
      if (ts.isFunctionLike(node)) return;
      if (ts.isReturnStatement(node) && node.expression) found.push(node.expression);
      else ts.forEachChild(node, walk);
    };
    walk(body);
    return found;
  }

  function alternatives(expressions, seen, budget) {
    const origins = expressions.map(peel).filter((node) => node && node.kind !== ts.SyntaxKind.NullKeyword
      && !(ts.isIdentifier(node) && node.text === "undefined" && !symbol(node)?.valueDeclaration));
    const found = origins.map((origin) => resolve(origin, seen, budget));
    return found.some((values) => !values.length) ? [] : found.flat();
  }

  function resolve(expression, seen, budget) {
    const node = peel(expression);
    if (!node || seen.has(node) || --budget.left < 0) return [];
    const next = new Set([...seen, node]);
    if (ts.isIdentifier(node)) {
      const key = symbol(node);
      const [from, name] = imported(key);
      if (from) return fromModule(from).map((value) => ({ ...value, members: name ? [name] : [] }));
      if (ts.isBindingElement(key?.valueDeclaration ?? node)) {
        const binding = key.valueDeclaration;
        const container = binding.parent;
        if (ts.isObjectBindingPattern(container) && ts.isVariableDeclaration(container.parent)) {
          return resolve(container.parent.initializer, next, budget)
            .map((value) => ({ ...value, members: [...value.members, (binding.propertyName || binding.name).getText()] }));
        }
      }
      return alternatives(values(key), next, budget);
    }
    const [base, name] = member(node);
    if (base) return resolve(base, next, budget).map((value) => ({ ...value, members: [...value.members, name] }));
    if (ts.isNewExpression(node)) return resolve(node.expression, next, budget);
    if (ts.isCallExpression(node)) {
      if (requireFunction(node.expression)) return paths(node.arguments[0], new Set(), budget).flatMap(fromModule);
      if (ts.isIdentifier(node.expression)) {
        return alternatives(returns(symbol(node.expression)?.valueDeclaration), next, budget);
      }
    }
    return [];
  }

  return (call) => {
    const budget = { left: BUDGET };
    const resolved = resolve(call.expression, new Set(), budget);
    const exports = new Map(resolved.filter((item) => item.members.length)
      .map((item) => [`${item.module}:${item.members.join(".")}`, item]));
    if (budget.left < 0 || exports.size !== 1) return undefined;
    const { module, members } = exports.values().next().value;
    return { module, export: members.join(".") };
  };
}

module.exports = { nativeResolver };
