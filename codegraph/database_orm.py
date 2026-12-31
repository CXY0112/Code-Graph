"""Find database mappings and predictable operations in SQLAlchemy and Django code."""

import ast
from dataclasses import dataclass, replace
from importlib.util import resolve_name

from .sql_templates import Text


@dataclass(frozen=True)
class Model:
    framework: str
    node: str
    table: tuple
    columns: tuple
    inferred: bool = False

    def column(self, name):
        return next((column for field, column in self.columns if field == name), None)


@dataclass(frozen=True)
class Field:
    model: Model
    name: str


@dataclass(frozen=True)
class Plan:
    model: Model
    verb: str
    reads: tuple = ()
    writes: tuple = ()
    alias: str = "default"
    dynamic: bool = False
    selected: bool = False
    projection: tuple = ()
    lineage: tuple = ()

    def add(self, *, read=(), write=(), **changes):
        return replace(self, reads=tuple(dict.fromkeys((*self.reads, *read))),
                       writes=tuple(dict.fromkeys((*self.writes, *write))), **changes)


def import_base(source, node):
    if not node.level:
        return node.module or ""
    try:
        return resolve_name("." * node.level + (node.module or ""), source.package)
    except ImportError:
        return ""


def bindings(statements):
    for node in statements:
        if isinstance(node, ast.Assign):
            for item in node.targets:
                if isinstance(item, ast.Name):
                    yield item.id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            yield node.target.id, node.value


def string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def call_name(node, imports):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join((imports.get(node.id, node.id), *reversed(parts)))
    return ""


def models(index):
    classes = {(node["path"], node["line"], node["name"]): node["id"] for node in index.nodes.values()
               if node["kind"] == "class"}
    result = {}
    for source in index.python_sources.values():
        if source.tree is None or not any(marker in source.content for marker in (b"__tablename__", b"django")):
            continue
        imports = {}
        for node in source.tree.body:
            if isinstance(node, ast.Import):
                imports.update((alias.asname or alias.name.split(".")[0], alias.name if alias.asname else alias.name.split(".")[0])
                               for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and (module := import_base(source, node)):
                imports.update((alias.asname or alias.name, f"{module}.{alias.name}") for alias in node.names)
            elif isinstance(node, ast.ClassDef):
                model = mapping(source, node, imports, classes.get((source.path, node.lineno, node.name)))
                if model:
                    name = ".".join(part for part in (source.module, node.name) if part)
                    result[source.project, name] = model
    return result


def mapping(source, node, imports, node_id):
    if not node_id:
        return None
    fields = dict(bindings(node.body))
    django = any(call_name(base, imports) == "django.db.models.Model" for base in node.bases)
    inferred = False
    if django:
        meta = next((dict(bindings(item.body)) for item in node.body if isinstance(item, ast.ClassDef) and item.name == "Meta"), {})
        if isinstance(meta.get("abstract"), ast.Constant) and meta["abstract"].value is True:
            return None
        label = string(meta.get("app_label")) or source.package.rsplit(".", 1)[-1]
        table = string(meta.get("db_table"))
        inferred = not table
        table = table or (f"{label}_{node.name.lower()}" if label else "")
        framework = "django"
        schema = ""
    else:
        table = string(fields.get("__tablename__"))
        if not table or not any(name.startswith("sqlalchemy") for name in imports.values()):
            return None
        framework = "sqlalchemy"
        args = fields.get("__table_args__")
        if isinstance(args, ast.Tuple) and args.elts:
            args = args.elts[-1]
        schema = next((string(value) for key, value in zip(args.keys, args.values) if string(key) == "schema"), "") if isinstance(args, ast.Dict) else ""
    if not table:
        return None
    columns = []
    primary = False
    for name, value in fields.items():
        if not isinstance(value, ast.Call):
            continue
        callee = call_name(value.func, imports)
        short = callee.rsplit(".", 1)[-1]
        keywords = {key.arg: key.value for key in value.keywords}
        if django and callee.startswith("django.db.models."):
            if short in {"ManyToManyField", "GenericForeignKey"} or not (short.endswith("Field") or short in {"ForeignKey", "OneToOneField"}):
                continue
            column = string(keywords.get("db_column")) or (f"{name}_id" if short in {"ForeignKey", "OneToOneField"} else name)
            columns.append((name, column))
            primary = primary or (isinstance(keywords.get("primary_key"), ast.Constant) and keywords["primary_key"].value is True)
        elif not django and callee.startswith("sqlalchemy.") and short in {"mapped_column", "Column"}:
            column = string(keywords.get("name")) or (string(value.args[0]) if value.args else "")
            columns.append((name, column or name))
    if django and not primary and not any(name == "id" for name, _ in columns):
        columns.insert(0, ("id", "id"))
    return Model(framework, node_id, (schema, table) if schema else (table,), tuple(columns), inferred)


def start(model, verb, fields=()):
    reads = fields or (tuple(column for _, column in model.columns) if verb == "SELECT" and model.framework == "sqlalchemy" else ())
    return Plan(model, verb, reads, dynamic=model.inferred, projection=reads if verb == "SELECT" else ())


def sqlalchemy_statement(verb, arguments, evaluate):
    if verb not in {"select", "insert", "update", "delete"} or not arguments:
        return None
    items = [evaluate(arg) for arg in arguments]
    mapped = [item.model if isinstance(item, Field) else item for item in items]
    if not isinstance(mapped[0], Model) or mapped[0].framework != "sqlalchemy" or any(item != mapped[0] for item in mapped):
        return None
    fields = tuple(item.name for item in items if isinstance(item, Field))
    if verb == "select" and any(isinstance(item, Model) for item in items):
        fields = ()
    return start(mapped[0], verb.upper(), fields)


DJANGO_READS = {"all", "filter", "exclude", "get", "values", "values_list", "first", "last", "count", "exists", "order_by", "using"}
DJANGO_WRITES = {"create": "INSERT", "update": "UPDATE", "delete": "DELETE"}


def extend(plan, method, call, evaluate):
    model = plan.model
    if model.framework == "django":
        fields = tuple(filter(None, (model.column(key.arg.split("__", 1)[0]) for key in call.keywords if key.arg)))
        if method == "using" and call.args:
            alias = evaluate(call.args[0])
            if isinstance(alias, Text) and not alias.dynamic and alias.value:
                return replace(plan, alias=alias.value)
            return replace(plan, alias=f"unknown:{call.lineno}:{call.col_offset}", dynamic=True)
        if method in DJANGO_WRITES:
            return replace(plan, verb=DJANGO_WRITES[method], writes=fields)
        if method in {"count", "exists"}:
            return replace(plan, selected=True, projection=())
        if method in {"values", "values_list", "order_by"} and call.args:
            values = tuple(filter(None, (model.column(string(arg).lstrip("-")) for arg in call.args)))
            return plan.add(read=values, selected=True, projection=values) if method != "order_by" else plan.add(read=values)
        return plan.add(read=fields) if method in DJANGO_READS else None
    if method in {"where", "filter", "order_by", "group_by", "having", "values"}:
        def referenced(arg):
            return [field for item in ast.walk(arg)
                    if isinstance(item, ast.Attribute) and isinstance(field := evaluate(item), Field)]

        fields = [field for arg in (*call.args, *(key.value for key in call.keywords)) for field in referenced(arg)]
        writes = tuple(filter(None, (model.column(key.arg) for key in call.keywords))) if method == "values" else ()
        lineage = list(plan.lineage)
        if method == "values":
            for key in call.keywords:
                if destination := model.column(key.arg):
                    lineage.extend((field.name, destination) for field in referenced(key.value) if field.model == model)
        return plan.add(read=(field.name for field in fields if field.model == model), write=writes,
                        lineage=tuple(lineage), dynamic=plan.dynamic or any(field.model != model for field in fields))
    return plan if method in {"limit", "offset", "distinct", "returning", "execution_options"} else None
