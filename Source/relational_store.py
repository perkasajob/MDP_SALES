"""Typed MySQL work datasets, isolated by run, with no Access/COM dependency.

The small collection/row interfaces let the already-tested business services
share one Python data-access layer during the migration. SQL always executes
on MySQL. Fixed typed dataset storage is supplied by fixed_store and fenced to the V2 schema.
"""

import contextlib
import datetime as dt
import decimal
import hashlib
import json
import pathlib
import re
import uuid

from sqlglot import exp
from sql_compiler import BusinessSQLCompiler, sql_literal


def identifier(name):
    return "`" + str(name).replace("`", "``") + "`"


def decode_record(text):
    def hook(value):
        if len(value) == 1:
            if "$decimal" in value:
                return decimal.Decimal(value["$decimal"])
            if "$datetime" in value:
                return dt.datetime.fromisoformat(value["$datetime"])
            if "$date" in value:
                return dt.date.fromisoformat(value["$date"])
            if "$bytes" in value:
                return bytes.fromhex(value["$bytes"])
        return value

    return json.loads(text, object_hook=hook)


class NamedCollection:
    def __init__(self, rows):
        self.rows = rows

    def __iter__(self):
        return iter(self.rows)

    def __len__(self):
        return len(self.rows)

    def __call__(self, key):
        if isinstance(key, int):
            return self.rows[key]
        return next(
            row for row in self.rows if row.Name.casefold() == str(key).casefold()
        )

    def Item(self, key):
        return self(key)


class Field:
    def __init__(self, specification, recordset=None):
        self.specification = specification
        self.Name = specification["name"]
        self.Type = int(specification.get("type", 12))
        self.Size = int(specification.get("size", 0))
        self.Attributes = int(specification.get("attributes", 0))
        self.recordset = recordset

    @property
    def Value(self):
        return self.recordset.current().get(self.Name)

    @Value.setter
    def Value(self, value):
        self.recordset.changes[self.Name] = value


class Table:
    Connect = ""

    def __init__(self, database, name, fields):
        self.database, self.Name = database, name
        self.Fields = NamedCollection([Field(field) for field in fields])

    def CreateField(self, name, kind, size=0):
        return Field({"name": name, "type": kind, "size": size})


class Tables:
    def __init__(self, database):
        self.database = database

    def __iter__(self):
        return iter(
            [
                Table(self.database, name, fields)
                for name, fields in self.database.schemas.items()
            ]
        )

    def __call__(self, name):
        key = self.database.logical_name(name)
        return Table(self.database, key, self.database.schemas[key])

    def Refresh(self):
        pass

    def Delete(self, name):
        self.database.drop_table(name)


class Parameter:
    def __init__(self, name):
        self.Name, self.Value = name, None


class Query:
    Connect = ""

    def __init__(self, database, sql, kind=0):
        self.database, self.SQL, self.Type = database, sql, kind
        declaration = re.match(r"\s*PARAMETERS\s+([^;]+);", sql, re.I)
        names = re.findall(r"(?:^|,)\s*(\w+)\s+", declaration[1]) if declaration else []
        names += re.findall(r"\b(pYear|pMonth)\b", sql, re.I)
        self.Parameters = NamedCollection([Parameter(n) for n in dict.fromkeys(names)])
        self.RecordsAffected = 0

    def values(self):
        return {p.Name: p.Value for p in self.Parameters}

    def bind_values(self, values):
        """Register supplied parameters even without a PARAMETERS declaration.

        Ad-hoc dashboard queries pass names such as pCompany and pOutlet
        explicitly. Retain those values alongside the discovered period and
        declared parameters, rather than silently dropping them.
        """
        existing = {p.Name.casefold(): p for p in self.Parameters}
        for name, value in values.items():
            name = str(name).strip("[]")
            if not re.fullmatch(r"[A-Za-z_]\w*", name):
                raise ValueError("Invalid SQL parameter name: " + name)
            parameter = existing.get(name.casefold())
            if parameter is None:
                parameter = Parameter(name)
                self.Parameters.rows.append(parameter)
                existing[name.casefold()] = parameter
            parameter.Value = value

    def OpenRecordset(self, kind=4):
        return self.database.open_rows(self.SQL, self.values(), kind != 4)

    def Execute(self, flags=128):
        self.RecordsAffected = self.database.execute(self.SQL, self.values())

    def Close(self):
        pass


class Queries:
    def __init__(self, database):
        self.database = database

    def __call__(self, name):
        record = self.database.queries[name.casefold()]
        return Query(self.database, record["sql"], record["type"])

    def __iter__(self):
        return iter([])


class Rows:
    def __init__(self, database, columns, rows, logical_table=None, editable=False):
        self.database, self.columns, self.rows = (
            database,
            columns,
            [dict(zip(columns, row)) for row in rows],
        )
        self.position, self.changes, self.adding = 0, {}, False
        self.logical_table, self.editable = logical_table, editable
        schema = {
            f["name"].casefold(): f for f in database.schemas.get(logical_table, [])
        }
        self.Fields = NamedCollection(
            [
                Field(schema.get(name.casefold(), {"name": name}), self)
                for name in columns
            ]
        )

    @property
    def EOF(self):
        return not self.adding and self.position >= len(self.rows)

    @property
    def RecordCount(self):
        return len(self.rows)

    def current(self):
        return {**({} if self.adding else self.rows[self.position]), **self.changes}

    def MoveNext(self):
        self.position += 1

    def MoveLast(self):
        self.position = max(0, len(self.rows) - 1)

    def GetRows(self, count):
        selected = self.rows[self.position : self.position + count]
        self.position += len(selected)
        return tuple(tuple(row[name] for row in selected) for name in self.columns)

    def AddNew(self):
        self.adding, self.changes = True, {}

    def Edit(self):
        self.adding, self.changes = False, {}

    def Update(self):
        if not self.logical_table:
            raise RuntimeError("Only physical work rows can be edited.")
        physical = identifier(self.database.resolve(self.logical_table))
        cursor = self.database.connection.cursor()
        values = {
            k: (v.replace(tzinfo=None) if isinstance(v, dt.datetime) else v)
            for k, v in self.changes.items()
        }
        fields = {
            f["name"].casefold(): f for f in self.database.schemas[self.logical_table]
        }
        for key, value in list(values.items()):
            field = fields[key.casefold()]
            if value is not None and field["type"] == 20:
                text = format(value, ".15g") if isinstance(value, float) else str(value)
                values[key] = decimal.Decimal(text).quantize(
                    decimal.Decimal(10) ** -int(field.get("scale", 8)),
                    rounding=decimal.ROUND_DOWN,
                )
            elif field["type"] in (10, 12) and isinstance(
                value, (int, float, decimal.Decimal)
            ):
                values[key] = format(decimal.Decimal(str(value)).normalize(), "f")
        if self.adding:
            cursor.execute(
                "INSERT INTO "
                + physical
                + " ("
                + ",".join(map(identifier, values))
                + ") VALUES ("
                + ",".join("?" for _ in values)
                + ")",
                *values.values(),
            )
            self.adding = False
        elif values:
            before = self.rows[self.position]
            schema = self.database.schemas[self.logical_table]
            keys = [
                f["name"]
                for f in schema
                if f.get("attributes", 0) & 16 and f["name"] in before
            ] or list(before)
            condition = " AND ".join(identifier(k) + " <=> ?" for k in keys)
            cursor.execute(
                "UPDATE "
                + physical
                + " SET "
                + ",".join(identifier(k) + "=?" for k in values)
                + " WHERE "
                + condition
                + " LIMIT 1",
                *values.values(),
                *[before[k] for k in keys],
            )
            before.update(values)
        self.changes = {}

    def Close(self):
        self.rows = []


class RelationalDatabase:
    def __init__(self, store, root):
        self.store, self.connection, self.root = (
            store,
            store.connection,
            pathlib.Path(root),
        )
        self.inventory = json.loads(
            (self.root / "Source" / "business_rules.json").read_text(encoding="utf-8")
        )
        self.reference_schemas = {
            t["name"]: t["fields"] for t in self.inventory["tables"]
        }
        self.queries = {q["name"].casefold(): q for q in self.inventory["queries"]}
        self.TableDefs, self.QueryDefs = Tables(self), Queries(self)
        self.compiler = BusinessSQLCompiler(self)
        self.schemas, self.physical, self.views, self.compiling, self.materialized = (
            {},
            {},
            {},
            set(),
            set(),
        )
        self.RecordsAffected = 0
        self.ensure_metadata()
        current = (
            self.connection.cursor()
            .execute(
                "SELECT namespace FROM pj_process_runs WHERE status<>'INITIALIZING' ORDER BY created DESC LIMIT 1"
            )
            .fetchone()
        )
        if current:
            self.use_workspace(current[0])
        else:
            self.create_workspace()

    def ensure_metadata(self):
        raise NotImplementedError("Implemented by fixed_store.RelationalDatabase")

    def use_workspace(self, namespace):
        self.namespace, self.schemas, self.physical, self.views, self.materialized = (
            namespace,
            {},
            {},
            {},
            set(),
        )
        for logical, physical, schema, materialized in (
            self.connection.cursor()
            .execute(
                "SELECT logical_name,physical_name,schema_json,materialized FROM pj_run_objects WHERE namespace=?",
                namespace,
            )
            .fetchall()
        ):
            self.schemas[logical] = json.loads(schema)
            self.physical[logical.casefold()] = physical
            if materialized:
                self.materialized.add(logical.casefold())

    def create_workspace(self, year=None, month=None):
        self.namespace = uuid.uuid4().hex[:12]
        self.schemas, self.physical, self.views, self.materialized = {}, {}, {}, set()
        self.connection.cursor().execute(
            "INSERT INTO pj_process_runs(namespace,tahun,bulan,status) VALUES(?,?,?,'INITIALIZING')",
            self.namespace,
            year,
            month,
        )
        for table in self.inventory["tables"]:
            name = table["name"]
            if name.startswith(("PERIOD_", "PANEL_BASE_")) or name in (
                "WFSources",
                "WFSettings",
            ):
                continue
            self.create_table(name, table["fields"], lazy=True)
        # Only migration-owned constants are seeded. Source caches load from
        # the V2 shared tables at run start; generated datasets are rebuilt.
        # All current business inputs were migrated into the shared schema.
        # Reference/table_data is an audit backup, never a runtime dependency.
        self.insert_many("WFSteps", self.inventory["steps"])
        today = dt.date.today()
        self.insert_many(
            "WFState",
            [
                dict(
                    id=1,
                    next_step=1,
                    status="READY",
                    run_id="",
                    run_year=year or today.year,
                    run_month=month or today.month,
                    output_folder=str(self.root / "Output"),
                    sample_limit=0,
                )
            ],
        )
        self.connection.cursor().execute(
            "UPDATE pj_process_runs SET status='READY',tahun=?,bulan=? WHERE namespace=?",
            year or today.year,
            month or today.month,
            self.namespace,
        )

    def generated_name(self, logical):
        raise NotImplementedError("Implemented by fixed_store.RelationalDatabase")

    def logical_name(self, name):
        return next(
            key for key in self.schemas if key.casefold() == str(name).casefold()
        )

    def known_physical(self, name):
        return self.physical.get(str(name).casefold()) or self.views.get(
            str(name).casefold()
        )

    def resolve(self, name):
        found = self.known_physical(name)
        if found:
            if (
                name.casefold() in self.physical
                and name.casefold() not in self.materialized
            ):
                self.materialize_source(name)
            return found
        definition = self.queries.get(str(name).casefold())
        if definition and definition["type"] in (0, 128):
            if name.casefold() in self.compiling:
                raise RuntimeError("Circular business view: " + name)
            self.compiling.add(name.casefold())
            try:
                sql, _, _ = self.compiler.compile(
                    definition["sql"],
                    {"pYear": self.period.year, "pMonth": self.period.month},
                )
                physical = self.generated_name(name)
                self.connection.cursor().execute(
                    "CREATE OR REPLACE VIEW " + identifier(physical) + " AS " + sql
                )
                self.views[name.casefold()] = physical
                return physical
            finally:
                self.compiling.remove(name.casefold())
        raise RuntimeError("Work dataset unavailable: " + str(name))

    def create_table(self, name, fields, lazy=False):
        raise NotImplementedError("Implemented by fixed_store.RelationalDatabase")

    def materialize_source(self, name):
        """Load only data actually used by the current business rules."""
        logical = self.logical_name(name)
        self.create_table(logical, self.schemas[logical])
        source = next(
            (n for n in self.store.manifest if n.casefold() == logical.casefold()), None
        )
        if not source or source.startswith("WF"):
            return
        columns = self.store.manifest[source]["columns"]
        projection = ",".join(map(identifier, columns))
        lower = {c.lower() for c in columns}
        condition = ""
        if {"tahun", "bulan"} <= lower:
            condition = f" WHERE tahun={self.period.year} AND bulan={self.period.month}"
        elif {"thn", "bln"} <= lower:
            condition = f" WHERE thn={self.period.year} AND bln={self.period.month}"
        elif source == "A_APL":
            start = dt.date(self.period.year, self.period.month, 1)
            end = (start + dt.timedelta(days=32)).replace(day=1)
            condition = f" WHERE TANGGAL>='{start}' AND TANGGAL<'{end}'"
        selection = (
            "SELECT "
            + projection
            + " FROM "
            + self.store.guarded_table(source)
            + condition
            + " ORDER BY _pj_row"
        )
        selection = self.coerce_selection(logical, columns, selection)
        self.connection.cursor().execute(
            "INSERT INTO "
            + identifier(self.physical[logical.casefold()])
            + " ("
            + projection
            + ") "
            + selection
        )

    def reset_source_cache(self):
        """A new period invalidates any dashboard preview cached before Run."""
        for source in self.store.manifest:
            if source.startswith("WF") or source.casefold() not in self.physical:
                continue
            logical = self.logical_name(source)
            if logical.casefold() not in self.materialized:
                continue
            fields = self.schemas[logical]
            self.drop_table(logical)
            self.create_table(logical, fields, lazy=True)

    def add_join_indexes(self, name):
        """Index the repeated business keys, avoiding full scans in joined updates."""
        schema = self.schemas[self.logical_name(name)]
        fields = {field["name"].casefold(): field for field in schema}
        candidates = [
            ("comid", "outid"),
            ("comid", "disid", "kode"),
            ("comid", "slhid"),
            ("tahun", "bulan"),
            ("proid",),
            ("kode",),
            ("kode_prod",),
            ("kode_comp",),
            ("id",),
            ("tpid",),
            ("mrid",),
            ("sektorid",),
            ("smid",),
            ("maker", "thn", "bln"),
            ("pejid", "tahun", "bulan"),
            ("divid", "jabid"),
            ("divid",),
        ]
        physical = identifier(self.resolve(name))
        existing = {
            row[2]
            for row in self.connection.cursor()
            .execute("SHOW INDEX FROM " + physical)
            .fetchall()
        }
        for names in candidates:
            if not all(n in fields for n in names):
                continue
            if len(names) == 1 and fields[names[0]].get("attributes", 0) & 16:
                continue
            index = "pj_key_" + "_".join(names)
            if index in existing:
                continue
            expressions = [
                identifier(fields[n]["name"])
                + (
                    "(" + str(min(fields[n].get("size") or 50, 50)) + ")"
                    if fields[n]["type"] in (10, 12)
                    else ""
                )
                for n in names
            ]
            self.connection.cursor().execute(
                "CREATE INDEX "
                + identifier(index)
                + " ON "
                + physical
                + " ("
                + ",".join(expressions)
                + ")"
            )

    def drop_table(self, name):
        raise NotImplementedError("Implemented by fixed_store.RelationalDatabase")

    def insert_many(self, table, records):
        if not records:
            return
        names = [f["name"] for f in self.schemas[self.logical_name(table)]]
        for offset in range(0, len(records), 100):
            batch = records[offset : offset + 100]
            self.connection.cursor().execute(
                "INSERT INTO "
                + identifier(self.resolve(table))
                + " ("
                + ",".join(map(identifier, names))
                + ") VALUES "
                + ",".join("(" + ",".join("?" for _ in names) + ")" for _ in batch),
                *[r.get(n) for r in batch for n in names],
            )

    @staticmethod
    def numeric_text(expression):
        return (
            "CASE WHEN MOD("
            + expression
            + ",1)=0 THEN CAST(CAST("
            + expression
            + " AS SIGNED) AS CHAR) ELSE TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM CAST("
            + expression
            + " AS CHAR))) END"
        )

    @staticmethod
    def decimal_transfer(expression, scale, floating=False):
        # Variant-to-Decimal conversion first stabilized a Double to 15
        # significant digits. Without that step, 0.2 becomes 0.19999 when
        # its binary approximation is truncated into a five-place field.
        if floating:
            expression = (
                "CASE WHEN "
                + expression
                + "=0 THEN 0 ELSE ROUND(CAST("
                + expression
                + " AS DECIMAL(38,16)),14-FLOOR(LOG10(ABS("
                + expression
                + ")))) END"
            )
        return "TRUNCATE((" + expression + ")," + str(scale) + ")"

    def coerce_selection(self, table, destination, selection):
        """Apply the verified field scales before MySQL's implicit rounding.

        The original engine truncated Decimal transfers, including a five-place
        discount and a two-place net unit price in intermediate sales data.
        Text destinations must retain integer item codes without scale suffixes.
        """
        probe = self.connection.cursor().execute(
            "SELECT * FROM (" + selection + ") AS _pj_probe LIMIT 0"
        )
        columns = probe.description
        fields = {
            f["name"].casefold(): f for f in self.schemas[self.logical_name(table)]
        }
        projections = []
        for target, column in zip(destination, columns):
            field = fields[target.casefold()]
            expression = "_pj_input." + identifier(column[0])
            if field["type"] == 20:
                expression = self.decimal_transfer(
                    expression, field.get("scale", 8), column[1] is float
                )
            elif field["type"] in (10, 12) and column[1] in (
                int,
                float,
                decimal.Decimal,
            ):
                expression = self.numeric_text(expression)
            projections.append(expression + " AS " + identifier(target))
        return (
            "SELECT " + ",".join(projections) + " FROM (" + selection + ") AS _pj_input"
        )

    def create_projection(self, target, selection):
        raise NotImplementedError("Implemented by fixed_store.RelationalDatabase")

    def execute(self, sql, values=None):
        alteration = re.match(
            r"\s*ALTER TABLE\s+\[([^]]+)\]\s+ALTER COLUMN\s+(\w+)\s+(COUNTER\(1,1\)|TEXT\((\d+)\))",
            sql,
            re.I,
        )
        if alteration:
            table, column = alteration[1], alteration[2]
            if alteration[3].upper().startswith("COUNTER"):
                self.connection.cursor().execute(
                    "ALTER TABLE "
                    + identifier(self.resolve(table))
                    + " AUTO_INCREMENT=1"
                )
            else:
                self.connection.cursor().execute(
                    "ALTER TABLE "
                    + identifier(self.resolve(table))
                    + " MODIFY COLUMN "
                    + identifier(column)
                    + " VARCHAR("
                    + alteration[4]
                    + ")"
                )
            return 0
        compiled, target, tree = self.compiler.compile(sql, values)
        if isinstance(tree, exp.Update):
            lookup = {
                physical: name
                for name, physical in (
                    (n, self.physical[n.casefold()]) for n in self.schemas
                )
            }
            aliases = {
                table.alias: table.name
                for table in tree.find_all(exp.Table)
                if table.alias
            }
            first = (
                next(tree.this.find_all(exp.Table), None)
                if not isinstance(tree.this, exp.Table)
                else tree.this
            )
            for assignment in tree.expressions:
                if not isinstance(assignment.this, exp.Column):
                    continue
                column = assignment.this
                table = column.table or (first.name if first else "")
                table = aliases.get(table, table)
                logical = lookup.get(table)
                field = next(
                    (
                        f
                        for f in self.schemas.get(logical, [])
                        if f["name"].casefold() == column.name.casefold()
                    ),
                    None,
                )
                if (
                    field
                    and field["type"] in (10, 12)
                    and isinstance(assignment.expression, exp.Column)
                ):
                    operand = assignment.expression
                    physical = aliases.get(operand.table, operand.table) or table
                    source_field = next(
                        (
                            f
                            for f in self.schemas.get(lookup.get(physical), [])
                            if f["name"].casefold() == operand.name.casefold()
                        ),
                        None,
                    )
                    if source_field and source_field["type"] not in (
                        8,
                        9,
                        10,
                        11,
                        12,
                        15,
                    ):
                        import sqlglot

                        # Numeric hierarchy keys stored in legacy text layouts
                        # must match text master keys without decimal padding.
                        expression = self.numeric_text(
                            operand.sql("mysql", identify=True)
                        )
                        assignment.set(
                            "expression", sqlglot.parse_one(expression, read="mysql")
                        )
                if field and field["type"] == 20:
                    floating = any(
                        isinstance(node, exp.Literal)
                        and not node.is_string
                        and "e" in node.this.lower()
                        for node in assignment.expression.walk()
                    )
                    for operand in assignment.expression.find_all(exp.Column):
                        physical = aliases.get(operand.table, operand.table) or table
                        source_fields = self.schemas.get(lookup.get(physical), [])
                        source_field = next(
                            (
                                f
                                for f in source_fields
                                if f["name"].casefold() == operand.name.casefold()
                            ),
                            None,
                        )
                        if source_field and source_field["type"] in (6, 7):
                            floating = True
                    expression = self.decimal_transfer(
                        assignment.expression.sql("mysql", identify=True),
                        field.get("scale", 8),
                        floating,
                    )
                    import sqlglot

                    assignment.set(
                        "expression", sqlglot.parse_one(expression, read="mysql")
                    )
            compiled = tree.sql("mysql", identify=True)
        if target:
            self.RecordsAffected = self.create_projection(target, compiled)
        else:
            if (
                isinstance(tree, exp.Insert)
                and isinstance(tree.this, exp.Table)
                and tree.expression
            ):
                # Access allowed trailing destination defaults in INSERT ...
                # SELECT *. MySQL needs the actual projected column list.
                selection = tree.expression.sql("mysql", identify=True)
                probe = self.connection.cursor().execute(
                    "SELECT * FROM (" + selection + ") AS _pj_probe LIMIT 0"
                )
                projected = [column[0] for column in probe.description]
                logical = next(
                    name
                    for name in self.schemas
                    if self.physical[name.casefold()] == tree.this.name
                )
                fields = {
                    f["name"].casefold(): f["name"] for f in self.schemas[logical]
                }
                if all(name.casefold() in fields for name in projected):
                    destination = [fields[name.casefold()] for name in projected]
                else:
                    destination = [f["name"] for f in self.schemas[logical]][
                        : len(projected)
                    ]
                selection = self.coerce_selection(logical, destination, selection)
                compiled = (
                    "INSERT INTO "
                    + identifier(tree.this.name)
                    + " ("
                    + ",".join(map(identifier, destination))
                    + ") "
                    + selection
                )
            elif (
                isinstance(tree, exp.Insert)
                and isinstance(tree.this, exp.Schema)
                and tree.expression
            ):
                logical = next(
                    name
                    for name in self.schemas
                    if self.physical[name.casefold()] == tree.this.this.name
                )
                destination = [column.name for column in tree.this.expressions]
                selection = self.coerce_selection(
                    logical, destination, tree.expression.sql("mysql", identify=True)
                )
                compiled = (
                    "INSERT INTO "
                    + identifier(tree.this.this.name)
                    + " ("
                    + ",".join(map(identifier, destination))
                    + ") "
                    + selection
                )
            self.RecordsAffected = self.connection.cursor().execute(compiled).rowcount
        return self.RecordsAffected

    def Execute(self, sql, flags=128):
        return self.execute(sql)

    def CreateQueryDef(self, name, sql):
        return Query(self, sql)

    def OpenRecordset(self, sql, kind=4):
        if not re.match(r"\s*(SELECT|PARAMETERS)\b", sql, re.I):
            sql = "SELECT * FROM [" + sql + "]"
        return self.open_rows(sql, editable=kind != 4)

    def open_rows(self, sql, values=None, editable=False):
        compiled, _, tree = self.compiler.compile(sql, values)
        cursor = self.connection.cursor().execute(compiled)
        columns = [col[0] for col in cursor.description]
        logical = None
        if isinstance(tree, exp.Select):
            table = tree.args.get("from_")
            if table and isinstance(table.this, exp.Table):
                physical = table.this.name
                logical = next(
                    (
                        name
                        for name in self.schemas
                        if self.physical[name.casefold()] == physical
                    ),
                    None,
                )
        return Rows(self, columns, cursor.fetchall(), logical, editable)

    def Close(self):
        pass
