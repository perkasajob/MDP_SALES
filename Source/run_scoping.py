"""Enforce run isolation for every SQL path, including direct native operations.

Fixed typed tables hold all runs. The scoped connection adds the current run to
writes and constrains reads/updates/deletes. Master tables are never rewritten.
DDL and publication use the explicit raw connection, never a selected run.
"""

import re
import sqlglot
from sqlglot import exp


def append_scope(selection, column, value):
    if isinstance(selection, exp.Union):
        append_scope(selection.this, column, value)
        append_scope(selection.expression, column, value)
    else:
        selection.select(
            exp.alias_(exp.Literal.string(value), column, quoted=True),
            append=True,
            copy=False,
        )


class ScopedCursor:
    def __init__(self, connection):
        self.connection = connection
        self.raw = connection.raw.cursor()

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def execute(self, sql, *args):
        db = self.connection.database
        if isinstance(sql, str) and re.match(
            r"\s*(SELECT|UPDATE|DELETE|INSERT)\b", sql, re.I
        ):
            names = {
                v["physical"]: (
                    "workspace_id" if k in ("WFState", "WFLog") else "run_id"
                )
                for k, v in db.catalog.items()
            }
            if any(name in sql for name in names):
                tree = sqlglot.parse_one(sql, read="mysql")
                scope = lambda alias, col: exp.EQ(
                    this=exp.column(col, table=alias or None, quoted=True),
                    expression=exp.Literal.string(db.namespace),
                )
                if isinstance(tree, exp.Insert):
                    target = (
                        tree.this.this
                        if isinstance(tree.this, exp.Schema)
                        else tree.this
                    )
                    if target.name in names:
                        col = names[target.name]
                        if not isinstance(tree.this, exp.Schema):
                            raise RuntimeError(
                                "Fixed dataset INSERT requires explicit business columns"
                            )
                        tree.this.append(
                            "expressions", exp.to_identifier(col, quoted=True)
                        )
                        if isinstance(tree.expression, exp.Values):
                            for row in tree.expression.expressions:
                                row.append(
                                    "expressions", exp.Literal.string(db.namespace)
                                )
                        else:
                            append_scope(tree.expression, col, db.namespace)
                # Subqueries in DML and all SELECTs read only the selected run.
                for select in list(tree.find_all(exp.Select)):
                    for table in list(select.find_all(exp.Table))[::-1]:
                        if (
                            table.name not in names
                            or table.find_ancestor(exp.Select) is not select
                        ):
                            continue
                        alias = table.alias_or_name
                        name = table.name
                        inner = (
                            exp.select("*")
                            .from_(exp.Table(this=exp.to_identifier(name, quoted=True)))
                            .where(scope("", names[name]))
                        )
                        table.replace(
                            exp.Subquery(
                                this=inner,
                                alias=exp.TableAlias(
                                    this=exp.to_identifier(alias, quoted=True)
                                ),
                                joins=table.args.get("joins"),
                            )
                        )
                if isinstance(tree, (exp.Update, exp.Delete)):
                    table = tree.this
                    if isinstance(table, exp.Table):
                        if table.name in names:
                            tree.where(
                                scope(table.alias_or_name, names[table.name]),
                                append=True,
                                copy=False,
                            )
                        for join in table.args.get("joins") or []:
                            if (
                                isinstance(join.this, exp.Table)
                                and join.this.name in names
                            ):
                                pred = scope(
                                    join.this.alias_or_name, names[join.this.name]
                                )
                                join.set("on", exp.and_(join.args.get("on"), pred))
                    for join in tree.args.get("joins") or []:
                        if isinstance(join.this, exp.Table) and join.this.name in names:
                            join.set(
                                "on",
                                exp.and_(
                                    join.args.get("on"),
                                    scope(
                                        join.this.alias_or_name, names[join.this.name]
                                    ),
                                ),
                            )
                sql = tree.sql("mysql", identify=True)
        db.last_sql = sql
        self.raw.execute(sql, *args)
        return self

    def executemany(self, sql, rows):
        for row in rows:
            self.execute(sql, *row)
        return self


class ScopedConnection:
    def __init__(self, raw, database):
        object.__setattr__(self, "raw", raw)
        object.__setattr__(self, "database", database)

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def __setattr__(self, name, value):
        setattr(self.raw, name, value)

    def cursor(self):
        return ScopedCursor(self)
