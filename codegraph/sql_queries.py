"""Extract table reads and writes using SQLGlot's expression and scope trees."""

import re

try:
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import ErrorLevel, SqlglotError
    from sqlglot.optimizer.scope import Scope, traverse_scope
except ImportError:
    sqlglot = None
    SqlglotError = ValueError


PARAMETER = re.compile(r"%(?:\([A-Za-z_]\w*\))?s\b")
TRANSACTION_START = re.compile(r"START\s+TRANSACTION\b", re.IGNORECASE)


def detect_dialect(text):
    if sqlglot is None:
        return ""
    try:
        tokens = sqlglot.tokenize(text)
    except SqlglotError:
        return ""
    dialects = set()
    for previous, current in zip(tokens, tokens[1:]):
        pair = previous.text.upper(), current.text.upper()
        if previous.token_type.name in {"STRING", "IDENTIFIER"} or current.token_type.name in {"STRING", "IDENTIFIER"}:
            continue
        if pair in {("INSERT", "IGNORE"), ("ENGINE", "=")}:
            dialects.add("mysql")
        if pair in {("INSERT", "OR"), ("PRAGMA", "TABLE_INFO"), ("VIRTUAL", "TABLE")}:
            dialects.add("sqlite")
    return next(iter(dialects)) if len(dialects) == 1 else ""


def statements(text, dialect):
    tokens = sqlglot.tokenize(text, read=dialect)
    start = None
    end = 0
    for token in tokens:
        if token.token_type.name == "SEMICOLON":
            if start is not None:
                yield start, end
            start = None
        else:
            if start is None:
                start = token.start
            end = token.end + 1
    if start is not None:
        yield start, end


def parse(text, dialect):
    if dialect == "mysql":
        if TRANSACTION_START.match(text):
            return None
        # Keep offsets stable and leave strings, quoted identifiers and comments intact.
        parts = list(text)
        for token in sqlglot.tokenize(text, read=dialect):
            if token.token_type.name == "MOD" and (match := PARAMETER.match(text, token.start)):
                parts[match.start():match.end()] = "?" + " " * (len(match[0]) - 1)
        text = "".join(parts)
    return sqlglot.parse_one(text, read=dialect, error_level=ErrorLevel.RAISE)


def selected_database(statement):
    if isinstance(statement, exp.Use) and isinstance(statement.this, exp.Table):
        return statement.this.name
    return None


def accesses(statement):
    if not isinstance(statement, (exp.Query, exp.Insert, exp.Update, exp.Delete, exp.Create,
                                  exp.Drop, exp.Alter, exp.TruncateTable)):
        return []

    reads = []
    for scope in traverse_scope(statement):
        for table in scope.tables:
            source = scope.sources.get(table.alias_or_name)
            if table.db or table.catalog or not isinstance(source, Scope):
                reads.append(table)

    target = statement.this
    if isinstance(target, exp.Schema):
        target = target.this
    writes = []
    if isinstance(statement, (exp.Insert, exp.Update, exp.Delete)) and isinstance(target, exp.Table):
        tables = [target, *(join.this for join in target.args.get("joins", ()))]
        using = statement.args.get("using")
        if isinstance(statement, exp.Delete) and isinstance(using, list):
            tables.extend(item for item in using if isinstance(item, exp.Table))
        aliases = {table.alias_or_name: table for table in tables if isinstance(table, exp.Table)}
        if isinstance(statement, exp.Update):
            if len(aliases) == 1:
                writes = [target]
            else:
                writes = [aliases.get(assignment.this.table, target) for assignment in statement.expressions
                          if isinstance(assignment, exp.EQ) and isinstance(assignment.this, exp.Column)
                          and (not assignment.this.table or assignment.this.table in aliases)]
            reads.extend(tables[1:])
        elif isinstance(statement, exp.Delete) and statement.args.get("tables"):
            writes = [aliases[alias.name] for alias in statement.args["tables"] if alias.name in aliases]
            reads.extend(table for table in tables if table not in writes)
        else:
            writes = [target]
            if isinstance(statement, exp.Delete):
                reads.extend(tables[1:])
        # UPDATE and DELETE can have table sources outside their SELECT subqueries.
        if isinstance(statement.args.get("from_"), exp.From):
            reads.append(statement.args["from_"].this)
    elif isinstance(statement, exp.TruncateTable):
        writes = statement.expressions
    elif isinstance(statement, (exp.Create, exp.Drop, exp.Alter)) and statement.kind in {"TABLE", "VIEW"}:
        writes = [target]

    result = []
    for direction, tables in (("read", reads), ("write", writes)):
        for table in tables:
            if isinstance(table, exp.Table) and isinstance(table.this, exp.Identifier):
                names = tuple(part.name for part in table.parts)
                result.append((direction, "sql-table", names))
    return result
