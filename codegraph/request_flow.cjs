const ts = require("typescript");

const is = (test, node) => node && test(node);
const literal = (node) => is(ts.isStringLiteralLike, node) ? node.text : undefined;

function unwrap(node) {
  while (node && (ts.isParenthesizedExpression(node) || ts.isAsExpression(node)
    || ts.isNonNullExpression(node) || ts.isSatisfiesExpression(node))) node = node.expression;
  return node;
}

function declaration(checker, node) {
  if (!node) return undefined;
  let symbol = checker.getSymbolAtLocation(node);
  if (symbol && (symbol.flags & ts.SymbolFlags.Alias)) symbol = checker.getAliasedSymbol(symbol);
  return symbol?.valueDeclaration;
}

function parameter(checker, scope, expression) {
  const declared = is(ts.isIdentifier, expression) && declaration(checker, expression);
  return scope && declared ? scope.parameters.indexOf(declared) : -1;
}

function initializer(checker, expression) {
  const node = is(ts.isIdentifier, expression) && declaration(checker, expression);
  if (is(ts.isVariableDeclaration, node) && (node.parent.flags & ts.NodeFlags.Const)) return node.initializer;
  if (is(ts.isBindingElement, node) && node.dotDotDotToken) return node.parent.parent.initializer;
  return undefined;
}

function baseEnv(checker, expression, depth = 0) {
  expression = unwrap(expression);
  if (!expression || depth > 6) return false;
  if (ts.isPropertyAccessExpression(expression)) {
    return expression.name.text === "NEXT_PUBLIC_APP_BASE_PATH" && expression.expression.getText() === "process.env";
  }
  if (ts.isBinaryExpression(expression) && [ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken]
    .includes(expression.operatorToken.kind)) return baseEnv(checker, expression.left, depth + 1);
  return baseEnv(checker, initializer(checker, expression), depth + 1);
}

function basePathHelper(checker, expression, depth = 0) {
  const fn = declaration(checker, expression);
  if (depth > 4 || !is(ts.isFunctionDeclaration, fn) || !fn.body || fn.parameters.length !== 1) return false;
  const returned = [...fn.body.statements].reverse().find(ts.isReturnStatement)?.expression;
  if (is(ts.isTemplateExpression, returned) && !returned.head.text && returned.templateSpans.length === 2
    && !returned.templateSpans[0].literal.text && !returned.templateSpans[1].literal.text) {
    return baseEnv(checker, returned.templateSpans[0].expression)
      && pathInputs(checker, fn, returned.templateSpans[1].expression, 1 + depth).some((item) => item.index === 0);
  }
  return Boolean(is(ts.isCallExpression, returned) && returned.arguments.length === 1
    && parameter(checker, fn, returned.arguments[0]) === 0 && basePathHelper(checker, returned.expression, depth + 1));
}

function pathInputs(checker, scope, expression, depth = 0) {
  expression = unwrap(expression);
  if (!expression || depth > 12) return [];
  const index = parameter(checker, scope, expression);
  if (index >= 0) return [{ index, base: false, guards: [] }];
  if (ts.isConditionalExpression(expression)) {
    return [[expression.whenTrue, true], [expression.whenFalse, false]].flatMap(([branch, value]) =>
      pathInputs(checker, scope, branch, depth + 1)
        .map((item) => ({ ...item, guards: [...item.guards, [expression.condition, value]] })));
  }
  if (ts.isTemplateExpression(expression) && expression.head.text === "/" && expression.templateSpans.length === 1
    && expression.templateSpans[0].literal.text === "") {
    return pathInputs(checker, scope, expression.templateSpans[0].expression, depth + 1);
  }
  if (ts.isCallExpression(expression) && basePathHelper(checker, expression.expression, depth + 1)) {
    return pathInputs(checker, scope, expression.arguments[0], depth + 1).map((item) => ({ ...item, base: true }));
  }
  return pathInputs(checker, scope, initializer(checker, expression), depth + 1);
}

function objectProperty(expression, name) {
  if (!is(ts.isObjectLiteralExpression, expression) || expression.properties.some((item) => ts.isSpreadAssignment(item)
    || is(ts.isComputedPropertyName, item.name))) return undefined;
  const items = expression.properties.filter((item) => (is(ts.isIdentifier, item.name) ? item.name.text : literal(item.name)) === name);
  return items.length === 1 && ts.isPropertyAssignment(items[0]) ? items[0].initializer : undefined;
}

function optionsInput(checker, scope, expression, depth = 0) {
  expression = unwrap(expression);
  if (depth > 8) return -1;
  const index = parameter(checker, scope, expression);
  if (index >= 0) return index;
  if (is(ts.isBinaryExpression, expression) && expression.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken
    && is(ts.isObjectLiteralExpression, expression.right) && !expression.right.properties.length) {
    return optionsInput(checker, scope, expression.left, depth + 1);
  }
  return expression ? optionsInput(checker, scope, initializer(checker, expression), depth + 1) : -1;
}

function methodOf(expression) {
  expression = unwrap(expression);
  if (!expression) return "GET";
  if (!ts.isObjectLiteralExpression(expression) || expression.properties.some((member) =>
    ts.isSpreadAssignment(member) || is(ts.isComputedPropertyName, member.name))) return undefined;
  const properties = expression.properties.filter((item) =>
    (is(ts.isIdentifier, item.name) ? item.name.text : literal(item.name)) === "method");
  if (properties.length === 0) return "GET";
  return literal(objectProperty(expression, "method"))?.toUpperCase();
}

function fetchOptions(checker, scope, expression) {
  let forwarded = optionsInput(checker, scope, expression);
  if (forwarded < 0 && is(ts.isObjectLiteralExpression, expression)) {
    const spreads = expression.properties.filter(ts.isSpreadAssignment);
    if (spreads.length === 1 && expression.properties.every((item) => item === spreads[0]
      || is(ts.isIdentifier, item.name) && item.name.text !== "method")) {
      forwarded = optionsInput(checker, scope, spreads[0].expression);
    }
  }
  return { forwarded, method: forwarded < 0 ? methodOf(expression) : undefined,
    defaultMethod: forwarded < 0 ? undefined : methodOf(scope.parameters[forwarded].initializer) };
}

function knownTruth(checker, scope, expression, args, depth = 0) {
  expression = unwrap(expression);
  if (!expression || depth > 12) return undefined;
  if (expression.kind === ts.SyntaxKind.TrueKeyword) return true;
  if (expression.kind === ts.SyntaxKind.FalseKeyword) return false;
  if (ts.isPrefixUnaryExpression(expression) && expression.operator === ts.SyntaxKind.ExclamationToken) {
    const value = knownTruth(checker, scope, expression.operand, args, depth + 1);
    return value === undefined ? undefined : !value;
  }
  if (ts.isPropertyAccessExpression(expression)) {
    const index = parameter(checker, scope, expression.expression);
    const input = index >= 0 && (args[index] || scope.parameters[index].initializer);
    if (input) return knownTruth(checker, scope, objectProperty(input, expression.name.text), args, depth + 1);
  }
  if (ts.isCallExpression(expression) && is(ts.isIdentifier, expression.expression)
    && expression.expression.text === "Boolean" && !declaration(checker, expression.expression)) {
    return knownTruth(checker, scope, expression.arguments[0], args, depth + 1);
  }
  if (ts.isBinaryExpression(expression)) {
    const left = knownTruth(checker, scope, expression.left, args, depth + 1);
    const right = knownTruth(checker, scope, expression.right, args, depth + 1);
    if (expression.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken) {
      return left === false || right === false ? false : left === true ? right : undefined;
    }
    if (expression.operatorToken.kind === ts.SyntaxKind.BarBarToken) {
      return left === true || right === true ? true : left === false ? right : undefined;
    }
  }
  return knownTruth(checker, scope, initializer(checker, expression), args, depth + 1);
}

function pathname(expression) {
  expression = unwrap(expression);
  if (is(ts.isTemplateExpression, expression)) {
    // Preserve only whole dynamic segments so they can match parameterized routes.
    let path = expression.head.text;
    for (const part of expression.templateSpans) {
      if (!path.endsWith("/") || (part.literal.text && !/^[/?#]/.test(part.literal.text))) return undefined;
      path += "{parameter}" + part.literal.text;
    }
    return path;
  }
  return literal(expression);
}

function requestFlow(graph, framework, site, unshadowed) {
  const wrappers = new Map();
  const invocations = [];

  function add(file, evidence, route, method, base = false, extra = {}) {
    if (!route?.startsWith("/") || route.startsWith("//") || !method) return;
    const prefix = base ? framework.basePath(file) : "";
    const path = prefix && route !== prefix && !route.startsWith(prefix + "/") ? prefix + route : route;
    graph.requests.push({ ...evidence, route: path, method, application: framework.application(file),
      next: framework.isNext(file), ...extra });
  }

  function observe(file, node, owner, scope, checker, target) {
    if (unshadowed(checker, node.expression, "fetch")) {
      const request = site(file, node, owner, undefined, "fetch");
      const [url, options] = node.arguments;
      const rule = fetchOptions(checker, scope, options);
      if (is(ts.isCallExpression, url) && basePathHelper(checker, url.expression)) {
        add(file, request, pathname(url.arguments[0]), rule.method, true);
      } else {
        add(file, request, pathname(url), rule.method);
      }
      if (!scope || owner.kind !== "function") return;
      for (const input of pathInputs(checker, scope, url)) {
        if (!wrappers.has(owner.id)) wrappers.set(owner.id, []);
        wrappers.get(owner.id).push({ ...input, ...rule, request, checker, scope });
      }
    } else if (target && node.arguments?.some((argument) => pathname(argument)?.startsWith("/"))) {
      invocations.push({ file, node, owner, target });
    }
  }

  function finish() {
    for (const { file, node, owner, target } of invocations) {
      const matches = new Map();
      for (const rule of wrappers.get(target) || []) {
        const { checker, scope, guards } = rule;
        const outcomes = guards.map(([condition, then]) => [knownTruth(checker, scope, condition, node.arguments), then]);
        if (outcomes.some(([result, then]) => result !== undefined && result !== then)) continue;
        const route = pathname(node.arguments[rule.index]);
        const method = rule.forwarded < 0 ? rule.method : node.arguments[rule.forwarded]
          ? methodOf(node.arguments[rule.forwarded]) : rule.defaultMethod;
        const candidate = outcomes.some(([result]) => result === undefined);
        const key = JSON.stringify([route, method, rule.base]);
        const previous = matches.get(key);
        if (!previous || (previous.candidate && !candidate)) matches.set(key, { route, method, base: rule.base, candidate, transport: rule.request });
      }
      for (const { route, method, base, candidate, transport } of matches.values()) {
        add(file, site(file, node, owner, undefined, node.expression.getText(file)), route, method, base,
          { conditional: candidate, transport });
      }
    }
  }

  return { observe, finish };
}

module.exports = { requestFlow };
