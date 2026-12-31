"""Resolve output columns to physical columns with SQLGlot scopes."""

from dataclasses import dataclass, field

from . import sql_queries


if sql_queries.sqlglot is not None:
    from sqlglot import exp
    from sqlglot.lineage import lineage
    from sqlglot.optimizer.qualify import qualify
    from sqlglot.optimizer.scope import Scope, build_scope, traverse_scope
    from sqlglot.schema import MappingSchema


@dataclass
class Columns:
    reads: set = field(default_factory=set)
    writes: set = field(default_factory=set)
    # A physical destination is a tuple. A string names a result column of this query.
    lineage: list = field(default_factory=list)


def table_parts(table):
    if isinstance(table, exp.Table) and isinstance(table.this, exp.Identifier):
        return tuple(item.name for item in table.parts)
    return ()


def declared_columns(statement):
    if not isinstance(statement, exp.Create) or statement.kind not in {"TABLE", "VIEW"}:
        return (), ()
    if not isinstance(statement.this, exp.Schema):
        return (), ()
    columns = tuple(item.name for item in statement.this.expressions if isinstance(item, (exp.ColumnDef, exp.Identifier)))
    return table_parts(statement.this.this), columns


def source_column(scope, column):
    source = scope.sources.get(column.table)
    if isinstance(source, Scope):
        return None
    parts = table_parts(source)
    return (*parts, column.name) if parts and column.name and not column.is_star else None


def schema_for(query, dialect, schema_columns):
    schema = MappingSchema(dialect=dialect)
    for scope in traverse_scope(query):
        for table in scope.tables:
            parts = table_parts(table)
            columns = schema_columns(parts) if parts else ()
            if columns and not isinstance(scope.sources.get(table.alias_or_name), Scope):
                schema.add_table(table, dict.fromkeys(columns, "UNKNOWN"), match_depth=False)
        sources = [source for _, source in scope.selected_sources.values()]
        if len(sources) > 1 and any(isinstance(source, exp.Table) and not schema_columns(table_parts(source)) for source in sources):
            # Incompletely known joins cannot establish the owner of unqualified columns.
            for column in scope.columns:
                if not column.table:
                    replacement = exp.Null()
                    if column.parent is scope.expression:
                        replacement = exp.alias_(replacement, column.name, quoted=True)
                    column.replace(replacement)
    return schema


def projection(statement, schema_columns):
    """Return the upstream SELECT plus physical destinations in projection order."""
    if isinstance(statement, exp.Query):
        return statement.copy(), (), (), False
    if not isinstance(statement, (exp.Insert, exp.Create, exp.Update, exp.Delete)):
        return None, (), (), False
    target = statement.this
    parts = table_parts(target.this if isinstance(target, exp.Schema) else target)
    columns = tuple(item.name for item in target.expressions if isinstance(item, (exp.ColumnDef, exp.Identifier))) if isinstance(target, exp.Schema) else ()
    if isinstance(statement, exp.Create) and statement.kind not in {"TABLE", "VIEW"}:
        return None, (), (), False
    if isinstance(statement, (exp.Update, exp.Delete)):
        if not parts or target.args.get("joins") or statement.args.get("from_") or statement.args.get("using"):
            return None, (), (), False
        assignments = [item for item in statement.expressions if isinstance(item, exp.EQ) and isinstance(item.this, exp.Column)]
        columns = tuple(item.this.name for item in assignments)
        values = [exp.alias_(item.expression.copy(), f"_value_{index}") for index, item in enumerate(assignments)]
        query = exp.select(*(values or [exp.Literal.number(1)]))
        query = query.from_(target.copy())
        if predicate := statement.args.get("where"):
            query.set("where", predicate.copy())
        return query, parts, columns, False
    if isinstance(statement, exp.Insert) and not columns:
        columns = tuple(schema_columns(parts))
    query = statement.expression
    if not isinstance(query, exp.Query) or isinstance(query, exp.Values):
        return None, parts, columns if isinstance(statement, exp.Insert) else (), False
    query = query.copy()
    if (with_clause := statement.args.get("with_")) and not query.args.get("with_"):
        query.set("with_", with_clause.copy())
    return query, parts, columns, isinstance(statement, exp.Create)


def analyze(statement, dialect, schema_columns):
    query, target, target_columns, creates = projection(statement, schema_columns)
    result = Columns(writes={(*target, name) for name in target_columns} if target else set())
    if query is None:
        return result
    schema = schema_for(query, dialect, schema_columns)
    query = qualify(query, dialect=dialect, schema=schema, validate_qualify_columns=False, identify=False)
    scope = build_scope(query)
    if scope is None:
        return result
    for inner in scope.traverse():
        for expression in inner.columns:
            if column := source_column(inner, expression):
                result.reads.add(column)
    outputs = query.named_selects
    if target and not target_columns and creates:
        # A CREATE AS or view without a column list adopts the query's output names.
        target_columns = tuple(outputs)
        result.writes.update((*target, name) for name in target_columns if name != "*")
    if target and len(target_columns) != len(outputs):
        return result
    if not outputs or len(set(outputs)) != len(outputs) or "*" in outputs:
        return result
    trees = lineage(None, query, schema, dialect=dialect, scope=scope, copy=False, trim_selects=False)
    for index, output in enumerate(outputs):
        tree = trees.get(output)
        if tree is None:
            continue
        destination = (*target, target_columns[index]) if target else output
        for leaf in tree.walk():
            parts = table_parts(leaf.expression)
            if parts and not leaf.downstream:
                name = leaf.name.rsplit(".", 1)[-1].strip('"`[]')
                if name and name != "*":
                    source = (*parts, name)
                    result.reads.add(source)
                    result.lineage.append((source, destination))
    return result
