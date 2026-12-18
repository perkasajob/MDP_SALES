"""Fixed-name, typed storage shared by all processing runs."""

import copy, datetime as dt, decimal, json, re
from relational_store import RelationalDatabase as PreviousDatabase, identifier
from run_scoping import ScopedConnection

# Large early-stage inputs unused by the step 358+ exports. Preserve their
# schemas and let resolve() load a master on demand if a later rule needs it.
EARLY_STAGE_INPUTS = (
    "D_sales_matching_outlet",
    "D_sales_outlet",
    "D_new_autosales_area_otc",
    "B_outlet_Upper",
    "A_LOKAL_XMATCHPRODUK",
    "A_xmatch_prodkodeproid",
    "D_new_autosales_xmatch_product",
    "D_mk2sql_dbo_tblproduk_lamda",
    "D_database_ql_tblsektorisasimr",
    "D_database_ql_tblsektor",
    "D_database_ql_tbloutletsektor",
    "D_database_ql_slh_null_outlet_tipe",
)


class RelationalDatabase(PreviousDatabase):
    def __init__(self, store, root):
        self.catalog = {}
        for logical, physical, schema in (
            store.connection.cursor()
            .execute(
                "SELECT logical_name,physical_name,schema_json FROM pj_dataset_catalog"
            )
            .fetchall()
        ):
            self.catalog[logical] = {"physical": physical, "fields": json.loads(schema)}
        super().__init__(store, root)
        store._fixed_database = self
        store.connection = ScopedConnection(store.connection, self)
        self.connection = store.connection

    @property
    def raw(self):
        return getattr(self.connection, "raw", self.connection)

    def use_workspace(self, run_id):
        super().use_workspace(run_id)
        # Another PC can have registered a dataset since this worker started.
        # Refresh the allowlist before issuing any SQL for the restored run.
        self.catalog = {
            logical: {"physical": physical, "fields": json.loads(schema)}
            for logical, physical, schema in self.raw.cursor()
            .execute(
                "SELECT logical_name,physical_name,schema_json FROM pj_dataset_catalog"
            )
            .fetchall()
        }

    def resolve(self, name):
        if not self.known_physical(name) and name.casefold() in self.queries:
            raise RuntimeError(
                "Saved SELECT rules must be compiled inline, not shared as mutable views: "
                + name
            )
        return super().resolve(name)

    def ensure_metadata(self):
        # Schema migration is explicit; startup never rewrites old storage.
        assert (
            self.connection.cursor()
            .execute("SELECT COUNT(*) FROM pj_process_runs")
            .fetchone()
            is not None
        )

    def generated_name(self, logical):
        canonical = next(
            (name for name in self.catalog if name.casefold() == logical.casefold()),
            None,
        )
        if canonical is not None:
            return self.catalog[canonical]["physical"]
        if logical.startswith("PANEL_BASE_"):
            import hashlib

            parent = next(
                (
                    n
                    for n in self.schemas
                    if "PANEL_BASE_" + hashlib.sha256(n.encode()).hexdigest()[:16]
                    == logical
                ),
                None,
            )
            stem = (
                "pj_base_"
                + re.sub("[^a-z0-9]+", "_", parent.lower() if parent else "additional")[
                    :48
                ]
            )
        else:
            stem = "pj_stage_" + re.sub("[^a-z0-9]+", "_", logical.lower())[:52]
        name = stem
        used = {v["physical"] for v in self.catalog.values()}
        number = 1
        while name in used:
            number += 1
            name = stem[:55] + "_" + str(number)
        self.catalog[logical] = {"physical": name, "fields": []}
        return name

    def create_table(self, name, fields, lazy=False):
        physical = self.generated_name(name)
        scope = "workspace_id" if name in ("WFState", "WFLog") else "run_id"
        self.schemas[name] = fields
        self.physical[name.casefold()] = physical
        self.catalog[name] = {"physical": physical, "fields": fields}
        c = self.raw.cursor()
        c.execute(
            "INSERT INTO pj_dataset_catalog(logical_name,physical_name,schema_json) VALUES(?,?,?) ON DUPLICATE KEY UPDATE schema_json=VALUES(schema_json)",
            name,
            physical,
            json.dumps(fields),
        )
        if not lazy:
            exists = c.execute(
                "SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?",
                physical,
            ).fetchone()
            if not exists:
                definitions = [identifier(scope) + " CHAR(12) NOT NULL"]
                auto = None
                for f in fields:
                    k = f["type"]
                    size = f.get("size") or 255
                    datatype = {
                        1: "TINYINT",
                        2: "SMALLINT",
                        3: "SMALLINT",
                        4: "BIGINT",
                        5: "DECIMAL(28,4)",
                        6: "DOUBLE",
                        7: "DOUBLE",
                        8: "DATETIME(6)",
                        9: "LONGBLOB",
                        11: "LONGBLOB",
                        12: "LONGTEXT",
                        15: "VARCHAR(40)",
                        16: "BIGINT",
                        20: "DECIMAL("
                        + str(f.get("precision", 28))
                        + ","
                        + str(f.get("scale", 8))
                        + ")",
                    }.get(k, "VARCHAR(" + str(size) + ")" if size <= 80 else "TEXT")
                    definition = identifier(f["name"]) + " " + datatype
                    if f.get("attributes", 0) & 16:
                        auto = f["name"]
                        definition = (
                            identifier(auto) + " BIGINT NOT NULL AUTO_INCREMENT"
                        )
                    elif f.get("default") not in (None, "") and datatype not in (
                        "TEXT",
                        "LONGTEXT",
                        "LONGBLOB",
                    ):
                        default = str(f["default"]).strip()
                        if re.fullmatch(r"-?\d+(?:\.\d+)?", default):
                            definition += " DEFAULT " + default
                        elif default in ('""', "''"):
                            definition += " DEFAULT ''"
                    definitions.append(definition)
                definitions.extend(
                    [
                        "created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)",
                        "modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)",
                    ]
                )
                definitions.append(
                    "PRIMARY KEY("
                    + identifier(scope)
                    + ","
                    + identifier(auto)
                    + "),INDEX pj_auto_id("
                    + identifier(auto)
                    + ")"
                    if auto
                    else "INDEX pj_run_scope(" + identifier(scope) + ")"
                )
                c.execute(
                    "CREATE TABLE "
                    + identifier(physical)
                    + " ("
                    + ",".join(definitions)
                    + ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci ROW_FORMAT=DYNAMIC"
                )
            self.materialized.add(name.casefold())
        c.execute(
            "INSERT INTO pj_run_objects(namespace,logical_name,physical_name,schema_json,materialized) VALUES(?,?,?,?,?) ON DUPLICATE KEY UPDATE physical_name=VALUES(physical_name),schema_json=VALUES(schema_json),materialized=VALUES(materialized)",
            self.namespace,
            name,
            physical,
            json.dumps(fields),
            int(not lazy),
        )
        if not lazy:
            self.add_join_indexes(name)

    def add_join_indexes(self, name):
        # Keep business lookup indexes from the verified calculator, plus the
        # leading run key needed to constrain each large shared dataset.
        super().add_join_indexes(name)
        physical = self.resolve(name)
        scope = "workspace_id" if name in ("WFState", "WFLog") else "run_id"
        c = self.raw.cursor()
        indexes = c.execute("SHOW INDEX FROM " + identifier(physical)).fetchall()
        existing = {r[2] for r in indexes}
        groups = {}
        for row in indexes:
            if row[2].startswith("pj_key_"):
                groups.setdefault(row[2], []).append(row)
        for key, rows in groups.items():
            composite = "pj_run_" + key[7:]
            if composite in existing:
                continue
            columns = [identifier(scope)] + [
                identifier(r[4]) + ("(" + str(r[7]) + ")" if r[7] else "")
                for r in sorted(rows, key=lambda r: r[3])
            ]
            c.execute(
                "CREATE INDEX "
                + identifier(composite)
                + " ON "
                + identifier(physical)
                + " ("
                + ",".join(columns)
                + ")"
            )

    def drop_table(self, name):
        logical = self.logical_name(name)
        physical = self.physical[logical.casefold()]
        if logical.casefold() in self.materialized:
            self.connection.cursor().execute("DELETE FROM " + identifier(physical))
            self.materialized.remove(logical.casefold())
        self.physical.pop(logical.casefold())
        self.schemas.pop(logical)
        self.raw.cursor().execute(
            "DELETE FROM pj_run_objects WHERE namespace=? AND logical_name=?",
            self.namespace,
            logical,
        )

    def create_projection(self, target, selection):
        if target.casefold() in self.physical:
            self.drop_table(target)
        schema = next(
            (
                copy.deepcopy(f)
                for n, f in self.reference_schemas.items()
                if n.casefold() == target.casefold()
            ),
            None,
        )
        probe = self.connection.cursor().execute(
            "SELECT * FROM (" + selection + ") _probe LIMIT 0"
        )
        description = probe.description
        fields = [col[0] for col in description]
        if schema is None:
            schema = []
            for col in description:
                kind = {
                    str: 12,
                    int: 4,
                    float: 7,
                    decimal.Decimal: 20,
                    dt.datetime: 8,
                    dt.date: 8,
                    bytes: 11,
                    bool: 1,
                }.get(col[1], 12)
                f = {"name": col[0], "type": kind, "size": col[3] or 0, "attributes": 0}
                if kind == 20:
                    f.update(precision=col[4] or 28, scale=col[5] or 0)
                schema.append(f)
        self.create_table(target, schema)
        selection = self.coerce_selection(target, fields, selection)
        return (
            self.connection.cursor()
            .execute(
                "INSERT INTO "
                + identifier(self.resolve(target))
                + " ("
                + ",".join(map(identifier, fields))
                + ") "
                + selection
            )
            .rowcount
        )

    def ensure_unpublished_workspace(self, *, regeneration=False):
        """Fork a published run before editing results or regenerating reports.

        Copy typed rows in one transaction. The old publication pointer remains
        unchanged until the new run completes; no dataset tables are created.
        """
        import uuid

        raw = self.raw.cursor()
        if not raw.execute(
            "SELECT 1 FROM pj_report_periods WHERE run_id=?", self.namespace
        ).fetchone():
            return self.namespace
        previous = self.namespace
        new = uuid.uuid4().hex[:12]
        objects = raw.execute(
            "SELECT logical_name,physical_name,schema_json,materialized FROM pj_run_objects WHERE namespace=?",
            previous,
        ).fetchall()
        connection = self.connection
        if not connection.autocommit:
            raise RuntimeError("Fork must precede the edit transaction")
        connection.autocommit = False
        try:
            raw.execute(
                "INSERT INTO pj_process_runs(namespace,status,tahun,bulan,source_sha256) SELECT ?,'DRAFT',tahun,bulan,source_sha256 FROM pj_process_runs WHERE namespace=?",
                new,
                previous,
            )
            raw.execute(
                "INSERT INTO pj_run_objects(namespace,logical_name,physical_name,schema_json,materialized) SELECT ?,logical_name,physical_name,schema_json,materialized FROM pj_run_objects WHERE namespace=?",
                new,
                previous,
            )
            skip = EARLY_STAGE_INPUTS if regeneration else ()
            if skip:
                raw.execute(
                    "UPDATE pj_run_objects SET materialized=0 WHERE namespace=? "
                    "AND logical_name IN (" + ",".join("?" for _ in skip) + ")",
                    new,
                    *skip,
                )
            for logical, physical, schema, materialized in objects:
                if not materialized or logical in skip:
                    continue
                scope = "workspace_id" if logical in ("WFState", "WFLog") else "run_id"
                columns = ",".join(identifier(f["name"]) for f in json.loads(schema))
                raw.execute(
                    "INSERT INTO "
                    + identifier(physical)
                    + " ("
                    + identifier(scope)
                    + ","
                    + columns
                    + ") SELECT ?,"
                    + columns
                    + " FROM "
                    + identifier(physical)
                    + " WHERE "
                    + identifier(scope)
                    + "=?",
                    new,
                    previous,
                )
            token = "PY_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + new[:4]
            raw.execute(
                "UPDATE pj_run_state SET run_id=? WHERE workspace_id=?", token, new
            )
            panels = self.catalog.get("WFPanels")
            if panels:
                raw.execute(
                    "UPDATE "
                    + identifier(panels["physical"])
                    + " SET run_token=? WHERE run_id=?",
                    token,
                    new,
                )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.autocommit = True
        self.use_workspace(new)
        return new
