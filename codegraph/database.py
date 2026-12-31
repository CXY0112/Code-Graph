"""Combine database files and embedded queries with the shared project graph."""

import bisect
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from uuid import NAMESPACE_URL, uuid5

from . import cypher_queries, database_orm, sql_columns, sql_queries
from .database_python import Connection, Queries, Text, exported_connections
from .indexer import discover
from .sql_templates import UNKNOWN


EXTENSIONS = frozenset({".sql", ".cypher"})
MAX_FILES = 500
MAX_QUERIES = 3000
MAX_RELATIONS = 9000
MAX_STATEMENTS = 6000
DIALECT = re.compile(r"^\s*--\s*dialect\s*:\s*(mysql|sqlite)\b", re.IGNORECASE)
ANALYZERS = {"sql": "sqlglot", "cypher": "cypher-pattern"}
SQL_START = re.compile(r"^(?:SELECT|WITH|INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)


def language_of(dialect):
    return "cypher" if dialect == "cypher" else "sql"


def identity(values):
    return uuid5(NAMESPACE_URL, json.dumps(values, ensure_ascii=False)).hex


def source_span(text, offsets, begin, end):
    def position(offset):
        line = bisect.bisect_right(offsets, offset)
        return line, len(text[offsets[line - 1]:offset].encode("utf-8"))

    start_line, column = position(begin)
    end_line, end_column = position(end)
    return start_line, column, end_line, end_column


def location(position):
    return dict(zip(("line", "column", "endLine", "endColumn"), position))


def dialect_for(path, text):
    if path.suffix.lower() == ".cypher":
        return "cypher"
    for line in text.splitlines()[:5]:
        if match := DIALECT.match(line):
            return match.group(1).lower()
    folder_hint = next((part.lower() for part in reversed(path.parts[:-1]) if part.lower() in {"mysql", "sqlite"}), "")
    return folder_hint or sql_queries.detect_dialect(text)


def table_identity(connection, parts):
    if connection.dialect == "sqlite":
        schema, name = ("main", parts[0]) if len(parts) == 1 else parts[-2:]
        return None, (schema.lower(), name.lower())
    if connection.dialect in {"", "mysql"} and len(parts) < 3:
        schema, name = (connection.database, parts[0]) if len(parts) == 1 else parts
        return schema, (name,)
    return connection.database, parts


@dataclass
class DatabaseIndex:
    nodes: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    data: list = field(default_factory=list)
    columns: list = field(default_factory=list)
    schemas: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    languages: set = field(default_factory=set)
    orm_frameworks: set = field(default_factory=set)
    parsed: dict = field(default_factory=dict)
    failed: set = field(default_factory=set)
    limited: bool = False
    query_count: int = 0
    statement_count: int = 0

    @property
    def analyzers(self):
        result = []
        for language in sorted(self.languages):
            parser = sql_queries.sqlglot if language == "sql" else None
            available = language == "cypher" or parser is not None
            analyzer = {"id": ANALYZERS[language], "language": language, "available": available,
                        "capabilities": ["source", "calls", "read", "write"] if available else ["source"]}
            if parser:
                analyzer["version"] = parser.__version__
                analyzer["capabilities"].extend(["column-read", "column-write", "lineage"])
            result.append(analyzer)
        for framework in sorted(self.orm_frameworks):
            result.append({"id": framework, "language": "sql", "available": True,
                           "capabilities": ["source", "calls", "read", "write", "column-read", "column-write", "lineage"]})
        return result

    def parse(self, text, connection):
        content = text.value
        dialect = connection.dialect
        if dialect == "cypher":
            for start, end, batch in cypher_queries.statements(content):
                if not self.count_statement():
                    return
                effects = cypher_queries.accesses(batch)
                if effects:
                    yield start, end, effects, connection, sql_columns.Columns()
            return
        for start, end in sql_queries.statements(content, dialect or None):
            if not self.count_statement():
                return
            try:
                statement = sql_queries.parse(content[start:end], dialect or None)
                if selected := sql_queries.selected_database(statement):
                    if UNKNOWN not in selected.casefold():
                        connection = replace(connection, database=selected)
                    continue
                effects = [item for item in sql_queries.accesses(statement) if known(item[2])]
            except sql_queries.SqlglotError:
                if text.dynamic:
                    if SQL_START.match(content[start:end]):
                        yield start, end, [], connection, sql_columns.Columns()
                    continue
                line = text.span[0] if text.span else content.count("\n", 0, start) + 1
                self.failed.add((text.path, line))
                continue
            columns = sql_columns.Columns()
            if not text.dynamic:
                self.register_schema(statement, connection)
            if effects:
                try:
                    columns = sql_columns.analyze(statement, dialect or None, lambda parts: self.schema(connection, parts))
                except (ValueError, RecursionError, sql_queries.SqlglotError):
                    pass  # Keep verified table edges when column qualification is unavailable.
            if effects or text.dynamic and SQL_START.match(content[start:end]):
                yield start, end, effects, connection, columns

    def schema(self, connection, parts):
        if not parts:
            return ()
        database, canonical = table_identity(connection, parts)
        return self.schemas.get((connection.dialect, connection.endpoint, database, canonical), ())

    def register_schema(self, statement, connection):
        parts, columns = sql_columns.declared_columns(statement)
        if parts and columns:
            database, canonical = table_identity(connection, parts)
            key = connection.dialect, connection.endpoint, database, canonical
            existing = self.schemas.setdefault(key, columns)
            if existing != columns:
                self.schemas[key] = ()

    def count_statement(self):
        if self.statement_count >= MAX_STATEMENTS:
            self.limited = True
            return False
        self.statement_count += 1
        return True

    def queries(self, text, connection, file):
        dialect = connection.dialect
        language = language_of(dialect)
        self.languages.add(language)
        if language == "sql" and sql_queries.sqlglot is None:
            return []
        if self.limited:
            return []
        key = text, connection.endpoint, connection.database, dialect
        if key in self.parsed:
            return self.parsed[key]
        result = []
        offsets = [] if text.span else [0, *(match.end() for match in re.finditer("\n", text.value))]
        try:
            for start, end, effects, origin, columns in self.parse(text, connection):
                effects = list(dict.fromkeys(effects))
                if self.query_count >= MAX_QUERIES or len(self.data) + len(effects) > MAX_RELATIONS:
                    self.limited = True
                    break
                position = text.span or source_span(text.value, offsets, start, end)
                resource = effects[0][2][-1] if effects else "目标待确认"
                verb = text.value[start:end].split(maxsplit=1)[0].upper()[:20]
                discriminator = (start, text.value[start:end] if text.dynamic else "", text.dynamic)
                result.append(self.record(file, position, origin, f"{verb} · {resource}", effects, columns,
                                          discriminator, text.dynamic, ANALYZERS[language]))
        except (ValueError, RecursionError, sql_queries.SqlglotError):
            if text.dynamic and text.span and SQL_START.match(text.value.lstrip()):
                result.append(self.record(file, text.span, connection, "SQL · 目标待确认", [], sql_columns.Columns(),
                                          (text.value, True), True, "sqlglot"))
            else:
                self.failed.add((text.path, text.span[0] if text.span else None))
        self.parsed[key] = result
        return result

    def record(self, file, position, connection, name, effects, columns, discriminator, dynamic, analyzer, model=None):
        line, _, end, _ = position
        node_id = "q:" + identity((file["path"], position, connection.dialect, connection.endpoint, connection.database, discriminator))
        if node_id in self.nodes:
            return node_id
        language = language_of(connection.dialect)
        metadata = {"dialect": connection.dialect or "generic", "dynamic": dynamic, "analyzer": analyzer}
        if connection.database:
            metadata["database"] = connection.database
        if model:
            metadata.update(ormModel=model.node, orm=model.framework)
        self.nodes[node_id] = {"id": node_id, "kind": "query", "name": name, "language": language,
                               "qualified": f"{file['path']}:{line} · {name}", "path": file["path"], "end": end,
                               "parent": file["id"], "group": file["group"], **location(position), **metadata}
        for direction, subtype, parts in effects:
            resource = self.resource(file, position, connection, subtype, parts, dynamic)
            source, target = (node_id, resource) if direction == "read" else (resource, node_id)
            self.data.append(self.relation(node_id, source, target, direction))
        self.record_columns(file, node_id, position, connection, columns, dynamic)
        self.query_count += 1
        return node_id

    def orm_query(self, file, position, connection, plan):
        if self.query_count >= MAX_QUERIES or len(self.data) >= MAX_RELATIONS:
            self.limited = True
            return None
        model = plan.model
        part = model.table
        reads = plan.reads
        projection = plan.projection
        if plan.verb == "SELECT" and model.framework == "django" and not plan.selected:
            projection = tuple(column for _, column in model.columns)
            reads = (*reads, *projection)
        effects = [("read" if plan.verb == "SELECT" else "write", "sql-table", part)]
        columns = sql_columns.Columns({(*part, column) for column in reads}, {(*part, column) for column in plan.writes})
        if plan.verb == "SELECT":
            columns.lineage.extend(((*part, column), column) for column in projection)
        columns.lineage.extend(((*part, source), (*part, target)) for source, target in plan.lineage)
        self.languages.add("sql")
        self.orm_frameworks.add(model.framework)
        return self.record(file, position, connection, f"{plan.verb} · {part[-1]}", effects, columns,
                           (model.node, plan.verb), plan.dynamic, model.framework, model)

    def relation(self, query, source, target, kind):
        evidence = self.nodes[query]
        return {"source": source, "target": target, "evidenceNode": query, "kind": kind,
                "label": self.nodes[source if kind in {"write", "column-write", "lineage"} else target]["qualified"],
                "analyzer": evidence["analyzer"], "dynamic": evidence["dynamic"],
                **{key: evidence[key] for key in ("line", "column", "endLine", "endColumn")}}

    def record_columns(self, file, query, position, connection, columns, dynamic):
        def physical(parts):
            return self.resource(file, position, connection, "sql-column", parts, dynamic)

        edges = []
        for direction, parts_set in (("column-read", columns.reads), ("column-write", columns.writes)):
            for parts in sorted(parts_set):
                if known(parts):
                    resource = physical(parts)
                    source, target = (query, resource) if direction == "column-read" else (resource, query)
                    edges.append(self.relation(query, source, target, direction))
        results = set()
        for origin, output in dict.fromkeys(columns.lineage):
            if not known(origin) or not known((output,) if isinstance(output, str) else output):
                continue
            target = self.result_column(file, query, position, output, dynamic) if isinstance(output, str) else physical(output)
            edges.append(self.relation(query, target, physical(origin), "lineage"))
            if isinstance(output, str) and target not in results:
                results.add(target)
                edges.append(self.relation(query, target, query, "column-write"))
        remaining = MAX_RELATIONS - len(self.columns)
        self.columns.extend(edges[:remaining])
        if len(edges) > remaining:
            self.limited = True

    def result_column(self, file, query, position, name, dynamic):
        node_id = "data:" + identity((query, name))
        self.nodes.setdefault(node_id, {"id": node_id, "kind": "data", "subtype": "sql-result-column", "name": name,
                                        "qualified": f"{self.nodes[query]['qualified']}.{name}", "namespace": query,
                                        "language": "sql", "path": file["path"], "group": file["group"], "parent": query,
                                        "line": position[0], "end": position[2], "dynamic": dynamic})
        return node_id

    def resource(self, file, position, connection, subtype, parts, dynamic):
        dialect = connection.dialect
        if subtype == "sql-column":
            table_node = self.resource(file, position, connection, "sql-table", parts[:-1], dynamic)
            database, table = table_identity(connection, parts[:-1])
            parts = (*table, parts[-1].lower() if dialect in {"sqlite", "mysql"} else parts[-1])
        else:
            table_node = file["id"]
            database, parts = table_identity(connection, parts)
        language = language_of(dialect)
        namespace = identity((dialect, connection.endpoint, database))
        node_id = "data:" + identity((namespace, subtype, parts))
        name = parts[-1]
        qualified = ".".join(part for part in (database, *parts) if part)
        line, _, end, _ = position
        self.nodes.setdefault(node_id, {"id": node_id, "kind": "data", "name": name, "language": language,
                                        "qualified": qualified, "namespace": namespace, "path": file["path"],
                                        "subtype": subtype, "dialect": dialect or "generic", "line": line, "end": end,
                                        **({"database": database} if database else {}),
                                        "parent": table_node, "group": file["group"], "dynamic": dynamic})
        if not dynamic:
            self.nodes[node_id]["dynamic"] = False
        return node_id


def known(parts):
    return bool(parts) and all(UNKNOWN not in part.casefold() for part in parts)


def script_connection(file):
    dialect = "" if file["dialect"] == "generic" else file["dialect"]
    return Connection(dialect, ("source",), None, "file")


def register_script_schemas(result, files, documents):
    if sql_queries.sqlglot is None:
        return
    for path, text in documents.items():
        connection = script_connection(files[path])
        if connection.dialect == "cypher" or not re.search(r"\bCREATE\s+(?:TABLE|VIEW)\b", text, re.IGNORECASE):
            continue
        try:
            for start, end in sql_queries.statements(text, connection.dialect or None):
                fragment = text[start:end]
                if not fragment.upper().startswith(("CREATE", "USE")):
                    continue
                try:
                    statement = sql_queries.parse(fragment, connection.dialect or None)
                    if selected := sql_queries.selected_database(statement):
                        connection = replace(connection, database=selected)
                    result.register_schema(statement, connection)
                except sql_queries.SqlglotError:
                    continue
        except (ValueError, RecursionError, sql_queries.SqlglotError):
            continue


def scan(root, python, *, paths=None):
    paths, warnings = discover(root, EXTENSIONS, limit=MAX_FILES, language="SQL/Cypher") if paths is None else (paths, [])
    result = DatabaseIndex(warnings=warnings)
    files = {}
    documents = {}
    for path in paths:
        path_info = PurePosixPath(path)
        try:
            text = (root / path).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            warnings.append(f"{path}：无法读取 SQL/Cypher 源码")
            text = ""
        documents[path] = text
        result.sources[path] = text.splitlines()
        dialect = dialect_for(path_info, text)
        file = {"id": f"f:{path}", "kind": "file", "name": path_info.name, "qualified": path,
                "language": language_of(dialect), "path": path, "line": 1, "end": len(result.sources[path]),
                "group": f"g:{path_info.parts[0]}", "dialect": dialect or "generic"}
        files[path] = result.nodes[file["id"]] = file

    register_script_schemas(result, files, documents)
    models = database_orm.models(python)
    exports = exported_connections(python.python_sources, models)
    owners = {(node["path"], node["line"], node["name"]): node["id"] for node in python.nodes.values()
              if node["kind"] == "function"}
    used = set()
    for source in python.python_sources.values():
        if source.tree is None or (not models and not exports and not any(module in source.content for module in
                                                        (b"sqlite3", b"mysql", b"MySQLdb", b"neo4j", b"sqlalchemy"))):
            continue
        collector = Queries(source, owners, documents, models, exports)
        try:
            collector.visit(source.tree)
        except RecursionError:
            warnings.append(f"{source.path}：查询表达式嵌套过深")
        for owner, position, connection, text in collector.sites:
            file = files.get(text.path) or python.nodes[f"f:{text.path}"]
            queries = result.queries(text, connection, file)
            if queries and text.path in files:
                used.add(text.path)
            for query in queries:
                result.calls.append({"source": owner, "target": query, "label": "执行查询", "dynamic": text.dynamic,
                                     "analyzer": ANALYZERS[language_of(connection.dialect)], **location(position)})
        for owner, position, connection, plan in collector.orm:
            query = result.orm_query(python.nodes[source.id], position, connection, plan)
            if query:
                result.calls.append({"source": owner, "target": query, "label": "执行查询", "dynamic": plan.dynamic,
                                     "analyzer": plan.model.framework, **location(position)})
        if result.limited:
            break

    for path, text in documents.items():
        if path not in used:
            result.queries(Text(text, path, None), script_connection(files[path]), files[path])
    if result.limited:
        warnings.append("已达到数据库查询扫描上限")
    if "sql" in result.languages and not sql_queries.sqlglot:
        warnings.append("未安装 SQLGlot，SQL 文件仍可浏览。请安装 requirements.txt 中的依赖。")
    if result.failed:
        warnings.extend(f"{path}{f':{line}' if line else ''}：部分数据库语句无法解析"
                        for path, line in sorted(result.failed, key=lambda site: (site[0], site[1] or 0))[:10])
        if len(result.failed) > 10:
            warnings.append(f"共 {len(result.failed)} 处数据库语句无法解析")
    return result
