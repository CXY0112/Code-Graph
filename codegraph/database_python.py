"""Bind statically known Python driver calls to query text and database identities."""

import ast
import ntpath
import posixpath
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from . import database_orm, sql_templates
from .database_orm import Field, Model, Plan
from .sql_templates import Text


DRIVERS = {
    "sqlite3.connect": "sqlite", "sqlite3.dbapi2.connect": "sqlite", "pymysql.connect": "mysql",
    "mysql.connector.connect": "mysql", "MySQLdb.connect": "mysql", "aiomysql.connect": "mysql",
    "neo4j.GraphDatabase.driver": "cypher", "neo4j.AsyncGraphDatabase.driver": "cypher",
}
NEO4J_TYPES = {"Driver": "driver", "AsyncDriver": "driver", "Session": "session", "AsyncSession": "session",
               "Transaction": "transaction", "ManagedTransaction": "transaction",
               "AsyncTransaction": "transaction", "AsyncManagedTransaction": "transaction"}
AIOMYSQL_CURSORS = {f"{module}.{name}" for module in ("aiomysql", "aiomysql.cursors")
                   for name in ("Cursor", "DictCursor", "SSCursor", "SSDictCursor")}
EXPORT_ROLES = {"orm-engine", "orm-factory", "connection", "driver", "pool"}


@dataclass(frozen=True)
class Symbol:
    name: str


@dataclass(frozen=True)
class Connection:
    dialect: str
    endpoint: tuple
    database: str | None
    role: str


def span(node):
    return node.lineno, node.col_offset, node.end_lineno, node.end_col_offset


def sqlite_path(value):
    if ntpath.splitdrive(value)[0] or "\\" in value:
        return ntpath.normcase(ntpath.normpath(value))
    return posixpath.normpath(value)


def argument(call, keys, position=None):
    return next((item.value for item in call.keywords if item.arg in keys),
                call.args[position] if position is not None and len(call.args) > position else None)


class Queries(ast.NodeVisitor):
    def __init__(self, source, owners, documents, models, exports):
        self.source = source
        self.owners = owners
        self.documents = documents
        self.models = models
        self.exports = exports
        self.owner = source.id
        self.values = {"__file__": PurePosixPath(source.path)}
        self.sites = []
        self.orm = []
        self.chained = set()

    def symbol(self, name):
        key = self.source.project, name
        return self.models.get(key) or self.exports.get(key) or Symbol(name)

    def visit_Import(self, node):
        for alias in node.names:
            root = alias.name.split(".")[0]
            self.values[alias.asname or root] = Symbol(alias.name if alias.asname else root)

    def visit_ImportFrom(self, node):
        if module := database_orm.import_base(self.source, node):
            for alias in node.names:
                self.values[alias.asname or alias.name] = self.symbol(f"{module}.{alias.name}")

    def visit_FunctionDef(self, node):
        self.function(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def function(self, node, attributes=None):
        outer, owner = self.values, self.owner
        self.owner = self.owners.get((self.source.path, node.lineno, node.name), owner)
        self.values = outer.copy()
        if attributes:
            self.values.update(attributes)
        params = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        params.extend(arg for arg in (node.args.vararg, node.args.kwarg) if arg)
        for arg in params:
            annotation = self.value(arg.annotation)
            role = NEO4J_TYPES.get(annotation.name.removeprefix("neo4j.")) if (
                isinstance(annotation, Symbol) and annotation.name.startswith("neo4j.")) else None
            self.values[arg.arg] = (Connection("cypher", (self.source.path, node.lineno, arg.arg), None, role)
                                    if role else None)
            if isinstance(annotation, Symbol) and annotation.name in {"sqlalchemy.orm.Session", "sqlalchemy.ext.asyncio.AsyncSession"}:
                self.values[arg.arg] = self.local_connection(node, "orm-session")
        for statement in node.body:
            self.visit(statement)
        fields = {key: value for key, value in self.values.items() if key.startswith("self.")}
        self.values, self.owner = outer, owner
        return fields

    def visit_ClassDef(self, node):
        methods = [item for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))]
        constructor = next((item for item in methods if item.name == "__init__"), None)
        attributes = self.function(constructor) if constructor else {}
        for method in methods:
            if method is not constructor:
                self.function(method, attributes)
        name = ".".join(part for part in (self.source.module, node.name) if part)
        self.values[node.name] = self.models.get((self.source.project, name))

    def visit_Assign(self, node):
        self.visit(node.value)
        value = self.value(node.value)
        for target in node.targets:
            self.assign(target, value)

    def visit_AnnAssign(self, node):
        if node.value:
            self.visit(node.value)
            self.assign(node.target, self.value(node.value))

    def visit_AugAssign(self, node):
        self.visit(node.value)
        left, right = self.value(node.target), self.value(node.value)
        if isinstance(node.op, ast.Add) and sql_templates.variants(left):
            self.assign(node.target, sql_templates.compose((left, right), self.source.path, span(node)))
        else:
            self.assign(node.target, None)

    def visit_Delete(self, node):
        for target in node.targets:
            self.assign(target, None)

    def assign(self, target, value):
        if isinstance(target, ast.Name):
            self.values[target.id] = value
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
            self.values[f"self.{target.attr}"] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self.assign(item, None)
        elif isinstance(target, ast.Starred):
            self.assign(target.value, None)

    def visit_With(self, node):
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars:
                self.assign(item.optional_vars, self.value(item.context_expr))
        for statement in node.body:
            self.visit(statement)

    visit_AsyncWith = visit_With

    def branches(self, *bodies):
        original = self.values.copy()
        results = []
        for body in bodies:
            self.values = original.copy()
            for statement in body:
                self.visit(statement)
            results.append(self.values)
        self.values = {}
        for key, value in results[0].items():
            choices = [branch.get(key) for branch in results]
            if all(choice == value for choice in choices):
                self.values[key] = value
            elif alternative := sql_templates.alternatives(choices):
                self.values[key] = alternative

    def visit_If(self, node):
        self.visit(node.test)
        self.branches(node.body, node.orelse)

    def visit_While(self, node):
        self.visit(node.test)
        self.branches(node.body, node.orelse)

    def visit_For(self, node):
        self.visit(node.iter)
        self.assign(node.target, None)
        self.branches(node.body, node.orelse)

    visit_AsyncFor = visit_For

    def visit_Try(self, node):
        self.branches([*node.body, *node.orelse], *[handler.body for handler in node.handlers])
        for statement in node.finalbody:
            self.visit(statement)

    visit_TryStar = visit_Try

    def visit_Match(self, node):
        self.visit(node.subject)
        self.branches([], *[case.body for case in node.cases])

    def value(self, node):
        if isinstance(node, ast.Name):
            return self.values.get(node.id)
        if isinstance(node, ast.Await):
            return self.value(node.value)
        if isinstance(node, ast.JoinedStr):
            return sql_templates.f_string(node, self.value, self.source.path, span(node))
        if isinstance(node, ast.IfExp):
            return sql_templates.alternatives((self.value(node.body), self.value(node.orelse)))
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                return Text(node.value, self.source.path, span(node))
            return node.value
        if isinstance(node, ast.Attribute):
            base = self.value(node.value)
            if isinstance(base, Symbol):
                return self.symbol(f"{base.name}.{node.attr}")
            if isinstance(base, Model):
                if base.framework == "django" and node.attr == "objects":
                    return database_orm.start(base, "SELECT")
                if name := base.column(node.attr):
                    return Field(base, name)
            if isinstance(node.value, ast.Name) and node.value.id == "self":
                return self.values.get(f"self.{node.attr}")
            if isinstance(base, PurePosixPath) and node.attr == "parent":
                return base.parent
        if isinstance(node, ast.BinOp):
            left, right = self.value(node.left), self.value(node.right)
            if isinstance(right, Text) and not right.dynamic and isinstance(left, PurePosixPath) and isinstance(node.op, ast.Div):
                return left / right.value
            if isinstance(node.op, ast.Add) and (sql_templates.variants(left) or sql_templates.variants(right)):
                return sql_templates.compose((left, right), self.source.path, span(node))
            if isinstance(node.op, ast.Mod) and isinstance(left, Text):
                return sql_templates.percent_string(left, node.right, self.value, self.source.path, span(node))
        if isinstance(node, ast.Call):
            return self.call_value(node)
        return None

    def literal(self, call, keys, position=None, default=None):
        arg = argument(call, keys, position)
        value = self.value(arg) if arg is not None else default
        return (None if value.dynamic else value.value) if isinstance(value, Text) else value

    def call_value(self, call):
        callee = self.value(call.func)
        if isinstance(callee, Connection) and callee.role == "orm-factory":
            return replace(callee, role="orm-session")
        if isinstance(callee, Symbol):
            if callee.name in DRIVERS:
                return self.connect(call, DRIVERS[callee.name])
            if callee.name == "aiomysql.create_pool":
                return replace(self.connect(call, "mysql"), role="pool")
            if callee.name.startswith("sqlalchemy."):
                return self.sqlalchemy(call, callee.name)
            if callee.name in {"pathlib.Path", "pathlib.PurePath"} and len(call.args) == 1:
                path = self.value(call.args[0])
                return path if isinstance(path, PurePosixPath) else None
            if callee.name == "neo4j.Query" and isinstance(text := self.value(argument(call, {"text"}, 0)), Text):
                return text
        if not isinstance(call.func, ast.Attribute):
            return None
        receiver = self.value(call.func.value)
        method = call.func.attr
        if method == "format" and isinstance(receiver, Text):
            return sql_templates.format_string(receiver, call, self.value, self.source.path, span(call))
        if isinstance(receiver, Plan):
            return database_orm.extend(receiver, method, call, self.value)
        if isinstance(receiver, Connection):
            if method == "cursor" and receiver.role == "connection":
                return replace(receiver, role="cursor")
            if method == "acquire" and receiver.role == "pool":
                return replace(receiver, role="connection")
            if method == "session" and receiver.role == "driver":
                return self.database(receiver, call, "session", "database")
            if method == "begin_transaction" and receiver.role == "session":
                return replace(receiver, role="transaction")
            if method in {"connect", "begin"} and receiver.role == "orm-engine":
                return replace(receiver, role="orm-session")
        if method == "cursor" and isinstance(cursor := self.value(argument(call, {"cursor"}, 0)), Symbol):
            if cursor.name in AIOMYSQL_CURSORS and receiver is None:
                # The explicit driver class identifies the dialect, but the connection stays local to this site.
                return Connection("mysql", (self.source.path, call.lineno, call.col_offset), None, "cursor")
        if isinstance(receiver, PurePosixPath):
            if method == "resolve":
                return receiver
            if method == "with_name":
                name = self.literal(call, {"name"}, 0)
                if isinstance(name, str) and name not in {"", ".", ".."} and PurePosixPath(name).name == name:
                    return receiver.with_name(name)
            if method == "read_text":
                path = posixpath.normpath(receiver.as_posix())
                if path in self.documents:
                    return Text(self.documents[path], path, None)
        return None

    def local_connection(self, node, role):
        return Connection("", (self.source.path, node.lineno, node.col_offset), None, role)

    def sqlalchemy(self, call, name):
        short = name.rsplit(".", 1)[-1]
        if short in {"create_engine", "create_async_engine"}:
            connection = self.local_connection(call, "orm-engine")
            url = self.literal(call, {"url"}, 0)
            if not isinstance(url, str):
                return connection
            try:
                parsed = urlsplit(url)
                dialect = parsed.scheme.split("+", 1)[0]
                if dialect == "sqlite":
                    path = parsed.path.removeprefix("/")
                    endpoint = (self.source.project, sqlite_path(path)) if path and path != ":memory:" and not parsed.query else connection.endpoint
                    return replace(connection, dialect=dialect, endpoint=endpoint)
                if dialect == "mysql" and parsed.hostname and parsed.path.strip("/"):
                    return Connection(dialect, (parsed.hostname.casefold(), parsed.port or 3306, None),
                                      parsed.path.strip("/"), "orm-engine")
            except ValueError:
                pass
            return connection
        if short in {"Session", "AsyncSession", "sessionmaker", "async_sessionmaker"}:
            bind = self.value(argument(call, {"bind"}, 0))
            role = "orm-factory" if short.endswith("sessionmaker") else "orm-session"
            return replace(bind, role=role) if isinstance(bind, Connection) else self.local_connection(call, role)
        if short == "text":
            return self.value(argument(call, {"text"}, 0))
        return database_orm.sqlalchemy_statement(short, call.args, self.value)

    def database(self, receiver, call, role, keyword):
        arg = argument(call, {keyword})
        name = self.literal(call, {keyword})
        if arg is None or isinstance(arg, ast.Constant) and name is None:
            return replace(receiver, role=role)
        if isinstance(name, str):
            return replace(receiver, database=name or None, role=role)
        scope = ast.dump(arg, include_attributes=False)
        return replace(receiver, endpoint=(*receiver.endpoint, scope), role=role)

    def connect(self, call, dialect):
        endpoint = self.source.path, call.lineno, call.col_offset
        if any(keyword.arg is None for keyword in call.keywords):
            return Connection(dialect, endpoint, None, "driver" if dialect == "cypher" else "connection")
        if dialect == "sqlite":
            path = self.literal(call, {"database"}, 0)
            if isinstance(path, str) and path and path != ":memory:" and not path.startswith("file:"):
                endpoint = self.source.project, sqlite_path(path)
            return Connection(dialect, endpoint, None, "connection")
        if dialect == "mysql":
            host = self.literal(call, {"host"}, 0, "localhost")
            port = self.literal(call, {"port"}, default=3306)
            socket = self.literal(call, {"unix_socket"})
            db = self.literal(call, {"database", "db"}, 3)
            if isinstance(host, str) and type(port) is int and (socket is None or isinstance(socket, str)) and isinstance(db, str):
                endpoint = host.casefold(), port, socket
            return Connection(dialect, endpoint, db if isinstance(db, str) else None, "connection")
        uri = self.literal(call, {"uri"}, 0)
        if isinstance(uri, str):
            try:
                address = urlsplit(uri)
                if address.hostname:
                    endpoint = address.hostname.casefold(), address.port or 7687
            except ValueError:
                pass
        return Connection(dialect, endpoint, None, "driver")

    def visit_Call(self, call):
        prefix = call.func.value if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Call) else None
        if prefix:
            self.chained.add(id(prefix))
        self.generic_visit(call)
        if prefix:
            self.chained.discard(id(prefix))
        if not isinstance(call.func, ast.Attribute):
            return
        receiver = self.value(call.func.value)
        method = call.func.attr
        if isinstance(receiver, Plan) and receiver.model.framework == "django":
            if id(call) not in self.chained and (plan := database_orm.extend(receiver, method, call, self.value)):
                connection = Connection("", ("django", self.source.project, plan.alias), None, "orm-session")
                self.orm.append((self.owner, span(call), connection, plan))
            return
        if not isinstance(receiver, Connection):
            return
        if receiver.role == "orm-session" and method in {"execute", "scalars", "scalar", "get"}:
            value = self.value(argument(call, {"statement", "entity"}, 0))
            if method == "get" and isinstance(value, Model):
                value = database_orm.start(value, "SELECT")
            if isinstance(value, Plan) and value.model.framework == "sqlalchemy":
                self.orm.append((self.owner, span(call), receiver, value))
            elif method != "get":
                self.record_text(call, receiver, value)
            return
        if receiver.role == "driver" and method == "execute_query":
            receiver = self.database(receiver, call, "driver", "database_")
        elif receiver.role in {"session", "transaction"} and method == "run":
            pass
        elif receiver.role in {"cursor", "connection"} and method in {"execute", "executemany", "executescript"}:
            pass
        else:
            return
        text = self.value(argument(call, {"query", "query_", "sql", "sql_script", "operation"}, 0))
        self.record_text(call, receiver, text)

    def record_text(self, call, receiver, text):
        for variant in sql_templates.variants(text):
            if variant.value.strip() and (not variant.dynamic or receiver.dialect != "cypher"):
                self.sites.append((self.owner, span(call), receiver, variant))


def exported_connections(sources, models):
    modules = [source for source in sources.values() if source.tree is not None and any(
        isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, (ast.Call, ast.Await))
        for node in source.tree.body)]
    current = {}
    # Resolve module-level constructors and simple imported bindings before indexing function bodies.
    for _ in range(3):
        following = {}
        for source in modules:
            evaluator = Queries(source, {}, {}, models, current)
            for statement in source.tree.body:
                if isinstance(statement, (ast.Import, ast.ImportFrom)):
                    evaluator.visit(statement)
                for name, value in database_orm.bindings((statement,)):
                    evaluator.values[name] = evaluator.value(value)
            for name, value in evaluator.values.items():
                if isinstance(value, Connection) and value.role in EXPORT_ROLES:
                    qualified = ".".join(part for part in (source.module, name) if part)
                    following[source.project, qualified] = value
        if following == current:
            break
        current = following
    return current
