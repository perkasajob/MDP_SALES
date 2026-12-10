"""Compile the verified business expressions to MySQL; never execute Access SQL.

Identifiers and literals are parsed separately. Table names are resolved only
through the per-run registry, and form values become typed literals/parameters.
The compiler cache avoids reparsing identical business rules within a run.
"""

import datetime as dt
import decimal
import re

import sqlglot
from sqlglot import exp


def sql_literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, (int, float, decimal.Decimal)):
        return str(value)
    if isinstance(value, (dt.date, dt.datetime)):
        value = (
            value.replace(tzinfo=None).isoformat(sep=" ")
            if isinstance(value, dt.datetime)
            else value.isoformat()
        )
    return "'" + str(value).replace("'", "''") + "'"


def normalize_business_sql(sql, values=None):
    """Normalize the legacy notation before parsing its expression tree."""
    sql = re.sub(r"^\s*PARAMETERS\b[^;]+;", "", sql, flags=re.I)

    def code(text):
        text = text.replace("!", ".")
        text = re.sub(r"\bInStr\s*\(", "PJ_INSTR(", text, flags=re.I)
        text = re.sub(r"\bTEXT\s*\((\d+)\)", r"VARCHAR(\1)", text, flags=re.I)
        return re.sub(r"\bLONG\b", "INT", text, flags=re.I)

    # Names may contain quotes, exclamation marks and employee #numbers. Only
    # SQL tokens outside existing string literals may be rewritten.
    tokens = re.compile(
        r"'(?:''|[^'])*'|\[[^]]*\]|\"(?:\"\"|[^\"])*\"|#(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?#"
    )
    pieces, previous = [], 0
    for match in tokens.finditer(sql):
        pieces.append(code(sql[previous : match.start()]))
        token = match[0]
        pieces.append(
            sql_literal(token[1:-1].replace('""', '"'))
            if token.startswith('"')
            else sql_literal(token[1:-1]) if token.startswith("#") else token
        )
        previous = match.end()
    pieces.append(code(sql[previous:]))
    sql = "".join(pieces)
    for name, value in (values or {}).items():
        pattern = (
            r"(?i)(?<![\w.])(?:\["
            + re.escape(str(name))
            + r"\]|"
            + re.escape(str(name))
            + r")(?!\w)"
        )
        parts = re.split(r"('(?:''|[^'])*')", sql)
        sql = "".join(
            part if i % 2 else re.sub(pattern, lambda _: sql_literal(value), part)
            for i, part in enumerate(parts)
        )
    # The retained delete rules always delete from exactly one physical table.
    deletion = re.match(r"^\s*DELETE\s+(.+?)\s+FROM\s+(.+)$", sql, re.I | re.S)
    if deletion and re.search(r"\bJOIN\b", deletion[2], re.I):
        alias = deletion[1].split(".")[0].strip()
        sql = "DELETE " + alias + " FROM " + deletion[2]
    else:
        sql = re.sub(
            r"^\s*DELETE\s+.+?\s+FROM\s+", "DELETE FROM ", sql, flags=re.I | re.S
        )
    return sql.strip().rstrip(";")


class BusinessSQLCompiler:
    def __init__(self, database):
        self.database = database

    def parse(self, sql, values=None):
        return sqlglot.parse_one(normalize_business_sql(sql, values), read="tsql")

    def compile(self, sql, values=None, resolve=True):
        tree = self.parse(sql, values)
        target = tree.args.get("into") if isinstance(tree, exp.Select) else None
        destination = target.this.name if target is not None else None
        if target is not None:
            tree.set("into", None)
        # Physical rows carry server audit timestamps. SELECT * in a business
        # rule still means its declared business columns, so audit metadata can
        # never leak into an Excel layout or an INSERT ... SELECT projection.
        schemas = getattr(self.database, "schemas", {})
        for selection in tree.find_all(exp.Select):
            tables = []
            if selection.args.get("from_"):
                tables.extend(selection.args["from_"].find_all(exp.Table))
            for join in selection.args.get("joins") or []:
                tables.extend(join.find_all(exp.Table))
            projections = []
            for projection in selection.expressions:
                star = isinstance(projection, exp.Star) or (
                    isinstance(projection, exp.Column)
                    and isinstance(projection.this, exp.Star)
                )
                qualifier = (
                    projection.table if isinstance(projection, exp.Column) else ""
                )
                candidates = [
                    t
                    for t in tables
                    if not qualifier
                    or t.alias_or_name.casefold() == qualifier.casefold()
                    or t.name.casefold() == qualifier.casefold()
                ]
                if star and len(candidates) == 1:
                    table = candidates[0]
                    logical = next(
                        (
                            name
                            for name in schemas
                            if name.casefold() == table.name.casefold()
                        ),
                        None,
                    )
                    if logical:
                        projections.extend(
                            exp.column(
                                f["name"], table=table.alias_or_name, quoted=True
                            )
                            for f in schemas[logical]
                        )
                        continue
                projections.append(projection)
            selection.set("expressions", projections)

        def concat_value(value):
            column = value.this if isinstance(value, exp.Paren) else value
            if isinstance(column, exp.Column):
                schemas = getattr(self.database, "schemas", {})
                possible = [
                    f
                    for table, fields in schemas.items()
                    for f in fields
                    if f["name"].casefold() == column.name.casefold()
                    and (
                        not column.table or table.casefold() == column.table.casefold()
                    )
                ]
                if possible and all(
                    f["type"] not in (8, 9, 10, 11, 12, 15) for f in possible
                ):
                    text = column.sql("mysql", identify=True)
                    # Preserve exact integer IDs in customer names. DECIMAL
                    # identifiers must not acquire '.00000000' during CONCAT.
                    value = sqlglot.parse_one(
                        "CASE WHEN MOD("
                        + text
                        + ",1)=0 THEN CAST(CAST("
                        + text
                        + " AS SIGNED) AS CHAR) ELSE TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM CAST("
                        + text
                        + " AS CHAR))) END",
                        read="mysql",
                    )
            return exp.Coalesce(this=value, expressions=[exp.Literal.string("")])

        def transform(node):
            if isinstance(node, exp.First):
                return exp.Anonymous(this="ANY_VALUE", expressions=[node.this])
            if isinstance(node, exp.BitwiseAnd):
                # Access concatenation treats a missing component as empty text.
                return exp.Concat(
                    expressions=[concat_value(node.this), concat_value(node.expression)]
                )
            if isinstance(node, exp.Anonymous):
                name = node.name.upper()
                args = node.expressions
                if name in ("CDBL", "CSNG"):
                    return exp.Mul(this=args[0], expression=exp.Literal.number("1e0"))
                if name in ("CLNG", "CINT"):
                    return exp.Cast(
                        this=args[0], to=exp.DataType.build("SIGNED", dialect="mysql")
                    )
                if name == "CDATE":
                    return exp.Cast(this=args[0], to=exp.DataType.build("DATETIME"))
                if name == "DATEVALUE":
                    return exp.Anonymous(this="DATE", expressions=args)
                if name == "FIRST":
                    return exp.Anonymous(this="ANY_VALUE", expressions=args)
                if name == "PJ_INSTR":
                    return exp.Anonymous(
                        this="LOCATE",
                        expressions=(
                            [args[2], args[1], args[0]]
                            if len(args) == 3
                            else [args[1], args[0]]
                        ),
                    )
                if name == "NZ":
                    return exp.Coalesce(
                        this=args[0], expressions=args[1:] or [exp.Literal.number(0)]
                    )
            if (
                isinstance(node, exp.Like)
                and isinstance(node.expression, exp.Literal)
                and node.expression.is_string
            ):
                pattern = (
                    node.expression.this.replace("\\", "\\\\")
                    .replace("%", "\\%")
                    .replace("_", "\\_")
                )
                node.set(
                    "expression",
                    exp.Literal.string(pattern.replace("*", "%").replace("?", "_")),
                )
            return node

        # Bottom-up makes nested concatenations and conversion functions safe.
        for node in list(tree.walk())[::-1]:
            replacement = transform(node)
            if replacement is not node:
                node.replace(replacement)
        for group in tree.find_all(exp.Group):
            # A constant is a value in the original rules, whereas MySQL
            # interprets a bare GROUP BY number as a projection ordinal.
            dynamic = [
                item
                for item in group.expressions
                if not (isinstance(item, exp.Literal) and not item.is_string)
            ]
            if dynamic:
                group.set("expressions", dynamic)
            else:
                group.set(
                    "expressions",
                    [
                        exp.Cast(this=item, to=exp.DataType.build("CHAR"))
                        for item in group.expressions
                    ],
                )
        if resolve:
            aliases = {
                table.alias.casefold()
                for table in tree.find_all(exp.Table)
                if table.alias
            }
            for table in list(tree.find_all(exp.Table)):
                logical = table.name
                if logical.casefold() in aliases:
                    continue
                definition = getattr(self.database, "queries", {}).get(
                    logical.casefold()
                )
                if (
                    logical.casefold() not in getattr(self.database, "physical", {})
                    and definition
                    and definition["type"] in (0, 128)
                ):
                    # Inline saved SELECT definitions. Shared views must never
                    # embed one user's selected run or overwrite another run.
                    nested_values = dict(values or {})
                    period = getattr(self.database, "period", None)
                    if period is not None:
                        nested_values.setdefault("pYear", period.year)
                        nested_values.setdefault("pMonth", period.month)
                    compiled, _, _ = self.compile(definition["sql"], nested_values)
                    alias = table.alias_or_name
                    table.replace(
                        exp.Subquery(
                            this=sqlglot.parse_one(compiled, read="mysql"),
                            alias=exp.TableAlias(
                                this=exp.to_identifier(alias, quoted=True)
                            ),
                            joins=table.args.get("joins"),
                        )
                    )
                    continue
                if logical:
                    table.set(
                        "this",
                        exp.to_identifier(self.database.resolve(logical), quoted=True),
                    )
            for column in tree.find_all(exp.Column):
                if column.table and column.table.casefold() not in aliases:
                    physical = self.database.known_physical(column.table)
                    if physical:
                        column.set("table", exp.to_identifier(physical, quoted=True))
        return tree.sql("mysql", identify=True), destination, tree
