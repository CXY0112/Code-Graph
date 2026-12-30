"""Resolve instance calls using local AST evidence."""

from __future__ import annotations

import ast
from collections import defaultdict
from functools import cached_property


def position(node):
    return node.lineno, node.col_offset


class Writes(ast.NodeVisitor):
    """Collect writes in one scope, retaining straight-line assignments."""

    def __init__(self, definition):
        self.events = defaultdict(list)
        self.returns = []
        self.generates = False
        self.nonlocal_names = set()
        self.assignments = {}
        self.direct = set(definition.body)
        for statement in definition.body:
            self.visit(statement)

    def visit_Assign(self, node):
        for target in node.targets:
            self.assignments[target] = (node.value, node in self.direct)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.assignments[node.target] = (node.value, node in self.direct)
            self.generic_visit(node)

    def visit_NamedExpr(self, node):
        self.assignments[node.target] = (node.value, False)
        self.generic_visit(node)

    def store(self, node, key):
        value, direct = self.assignments.get(node, (None, False))
        end = (value.end_lineno, value.end_col_offset) if value is not None else position(node)
        self.events[key].append((end, value, direct))

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.store(node, node.id)

    def visit_Attribute(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)) and isinstance(node.value, ast.Name):
            self.store(node, (node.value.id, node.attr))
        self.generic_visit(node)

    def visit_Return(self, node):
        self.returns.append(node.value)
        self.generic_visit(node)

    def visit_Yield(self, _node):
        self.generates = True

    visit_YieldFrom = visit_Yield

    def visit_Global(self, node):
        self.nonlocal_names.update(node.names)

    visit_Nonlocal = visit_Global

    def visit_FunctionDef(self, node):
        self.store(node, node.name)

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_Import(self, node):
        for alias in node.names:
            self.store(node, alias.asname or alias.name.split(".")[0])

    visit_ImportFrom = visit_Import

    def visit_ExceptHandler(self, node):
        if node.name:
            self.store(node, node.name)
        self.generic_visit(node)

    def visit_MatchAs(self, node):
        if node.name:
            self.store(node, node.name)
        self.generic_visit(node)

    visit_MatchStar = visit_MatchAs

    def visit_MatchMapping(self, node):
        if node.rest:
            self.store(node, node.rest)
        self.generic_visit(node)

    def visit_Lambda(self, _node):
        pass

    # Keep stores from comprehensions conservative: they cannot provide a
    # straight-line receiver assignment into the enclosing scope.
    visit_ListComp = ast.NodeVisitor.generic_visit
    visit_SetComp = visit_ListComp
    visit_DictComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp


class InstanceCalls:
    def __init__(self, resolver):
        self.resolver = resolver
        self.scopes = resolver.scopes
        self.writes = {}
        self.fields = {}
        self.unresolved_by_owner = defaultdict(list)
        self.unresolved_by_method = defaultdict(list)

    def index(self, scope):
        if scope.owner not in self.writes:
            self.writes[scope.owner] = Writes(scope.definition)
        return self.writes[scope.owner]

    def remember(self, scope, call, label):
        if scope.kind == "function" and isinstance(call.func, ast.Attribute):
            site = (scope, call, label)
            self.unresolved_by_owner[scope.owner].append(site)
            self.unresolved_by_method[call.func.attr].append(site)

    def related(self, anchor, name):
        edges = []
        seen = set()
        outgoing = self.unresolved_by_owner.get(anchor, ())
        incoming = self.unresolved_by_method.get(name, ())
        for scope, call, label in (*outgoing, *incoming):
            key = scope.owner, *position(call)
            if key in seen:
                continue
            seen.add(key)
            edges.extend(edge for edge in self.candidates_at(scope, call, label)
                         if scope.owner == anchor or edge["target"] == anchor)
        return edges

    def candidates_at(self, scope, call, label):
        for target in sorted(self.methods(scope, call, possible=True)):
            yield {"source": scope.owner, "target": target, "line": call.lineno, "column": call.col_offset,
                   "endLine": call.end_lineno, "endColumn": call.end_col_offset,
                   "label": label, "dynamic": True, "analyzer": "python-ast"}

    def candidates(self, exclude=()):
        return [edge for owner, sites in self.unresolved_by_owner.items() if owner not in exclude
                for scope, call, label in sites for edge in self.candidates_at(scope, call, label)]

    def methods(self, scope, call, possible=False):
        if not isinstance(call.func, ast.Attribute):
            return set()
        try:
            types = self.types(scope, call.func.value, position(call), possible, set())
        except RecursionError:
            return set()
        if not possible and len(types) != 1:
            return set()
        return {method for owner in types if (method := self.method(owner, call.func.attr))}

    def method(self, owner, name):
        seen = set()
        while owner and owner not in seen:
            seen.add(owner)
            scope = self.scopes[owner]
            if name in scope.bindings:
                target = self.resolver.reference(scope.bindings[name], (), set(), self.resolver.projects[scope.owner])
                return target if target and self.scopes[target].kind == "function" else None
            bases = scope.definition.bases
            owner = self.resolve_class(scope.parent, bases[0]) if len(bases) == 1 else None
        return None

    def resolve_class(self, scope, expression):
        target = self.resolver.resolve_call(scope, expression)
        return target if target and self.scopes[target].kind == "class" else None

    def types(self, scope, expression, before, possible, trail):
        key = scope.owner, expression
        if expression is None or key in trail:
            return set()
        trail = trail | {key}
        if isinstance(expression, ast.Call):
            return self.call_types(scope, expression, possible)
        if isinstance(expression, ast.IfExp):
            if not possible:
                return set()
            return (self.types(scope, expression.body, before, True, trail)
                    | self.types(scope, expression.orelse, before, True, trail))
        if isinstance(expression, ast.Name):
            return self.local_types(scope, expression.id, before, possible, trail)
        if isinstance(expression, ast.Attribute) and isinstance(expression.value, ast.Name):
            return self.attribute_types(scope, expression.value.id, expression.attr, before, possible, trail)
        return set()

    def local_types(self, scope, name, before, possible, trail):
        index = self.index(scope)
        if name in index.nonlocal_names:
            return set()
        history = [event for event in index.events.get(name, ()) if event[0] <= before]
        latest = max((event[0] for event in history if event[2]), default=None)
        if latest is not None:
            history = [event for event in history if event[0] >= latest]
        if not possible and (len(history) != 1 or latest is None):
            return set()
        types = self.write_types(scope, history, possible, trail)
        if possible and latest is None and scope.kind == "function":
            args = scope.definition.args
            for param in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                if param.arg == name:
                    types.update(self.annotation_types(scope.parent, param.annotation))
                    break
        return types

    def write_types(self, scope, writes, possible, trail):
        return set().union(*(self.types(scope, value, position(value), possible, trail)
                             for _, value, _ in writes if value is not None))

    def attribute_types(self, scope, receiver, name, before, possible, trail):
        bindings = scope.bindings.get(receiver, set())
        if len(bindings) != 1:
            return set()
        kind, owner = next(iter(bindings))
        if kind != "receiver" or receiver != "self":
            return set()
        field = self.class_fields(owner).get(name, ())
        if not possible and (len(field) != 1 or field[0][0].definition.name != "__init__"):
            return set()
        types = set()
        for method, writes in field:
            relevant = [event for event in writes if method is not scope or event[0] <= before]
            if possible or (len(relevant) == 1 and relevant[0][2]):
                types.update(self.write_types(method, relevant, possible, trail))
        return types

    def class_fields(self, owner):
        if owner not in self.fields:
            fields = defaultdict(list)
            for bindings in self.scopes[owner].bindings.values():
                for kind, target in bindings:
                    if kind != "symbol" or self.scopes[target].kind != "function":
                        continue
                    method = self.scopes[target]
                    if method.bindings.get("self") != {("receiver", owner)}:
                        continue
                    for key, writes in self.index(method).events.items():
                        if isinstance(key, tuple) and key[0] == "self":
                            fields[key[1]].append((method, writes))
            self.fields[owner] = fields
        return self.fields[owner]

    def call_types(self, scope, expression, possible):
        target = self.resolver.resolve_call(scope, expression.func)
        if not target:
            return set()
        callee = self.scopes[target]
        if callee.kind == "class":
            return {target}
        if callee.kind != "function" or isinstance(callee.definition, ast.AsyncFunctionDef):
            return set()
        index = self.index(callee)
        if index.generates:
            return set()
        returns = index.returns
        if len(returns) == 1 and isinstance(returns[0], ast.Call):
            returned = returns[0].func
            concrete = self.resolve_class(callee, returned)
            is_classmethod = any(isinstance(item, ast.Name) and item.id == "classmethod"
                                 for item in callee.definition.decorator_list)
            if is_classmethod and isinstance(returned, ast.Name) and isinstance(expression.func, ast.Attribute):
                receiver = self.resolve_class(scope, expression.func.value)
                if receiver and callee.bindings.get(returned.id) == {("receiver", receiver)}:
                    concrete = receiver
            if concrete:
                return {concrete}
        if possible:
            return self.annotation_types(callee.parent, callee.definition.returns)
        return set()

    def annotation_types(self, scope, annotation):
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            try:
                annotation = ast.parse(annotation.value, mode="eval").body
            except (SyntaxError, ValueError, RecursionError):
                return set()
            if isinstance(annotation, ast.Constant):
                return set()
        if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
            return self.annotation_types(scope, annotation.left) | self.annotation_types(scope, annotation.right)
        if isinstance(annotation, ast.Subscript):
            form = ast.unparse(annotation.value).rsplit(".", 1)[-1]
            if form in {"Optional", "Union"}:
                items = annotation.slice.elts if isinstance(annotation.slice, ast.Tuple) else (annotation.slice,)
                return set().union(*(self.annotation_types(scope, item) for item in items))
        if annotation is None:
            return set()
        owner = self.resolve_class(scope, annotation)
        if not owner:
            return set()
        return self.descendants(owner)

    @cached_property
    def inheritance(self):
        children = defaultdict(set)
        for scope in self.scopes.values():
            if scope.kind == "class":
                for base in scope.definition.bases:
                    owner = self.resolve_class(scope.parent, base)
                    if owner:
                        children[owner].add(scope.owner)
        return children

    def descendants(self, owner):
        children = self.inheritance
        result = {owner}
        pending = [owner]
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in result:
                    result.add(child)
                    pending.append(child)
        return result
