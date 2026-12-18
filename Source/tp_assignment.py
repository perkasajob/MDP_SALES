"""Manual TP assignments for report lines, with a shared audit trail.

Decisions identify an outlet by period, company and distributor. They never use the generated row number or change amounts.
Only an explicit user selection can supply a missing TP and its reporting chain.
"""

import datetime as dt
import decimal
import hashlib
import json

KEY_FIELDS = ("tahun", "bulan", "comid", "disid", "outid")
CHAIN_FIELDS = (
    "MRID",
    "MRNAME",
    "SPVID",
    "SPVNAME",
    "DMID",
    "DMNAME",
    "AMID",
    "AMNAME",
    "RMID",
    "RMNAME",
    "SMID",
    "SMNAME",
    "GSMID",
    "GSMNAME",
)
REPORT_TABLE = "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull"


def canonical_identifier(value):
    """Avoid Decimal/float spelling differences when building stable keys."""
    if value is None:
        return None
    if isinstance(value, (int, float, decimal.Decimal)):
        return format(decimal.Decimal(str(value)).normalize(), "f")
    return str(value)


def outlet_assignment_identity(row):
    values = {name: canonical_identifier(row[name]) for name in KEY_FIELDS}
    serialized = json.dumps(values, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest(), values


def hierarchy_identity(row):
    values = {name: canonical_identifier(row[name]) for name in CHAIN_FIELDS}
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class TPAssignmentMixin:
    """Used by SalesWorkflow on its existing serialized database worker."""

    def ensure_shared_tp_assignment_table(self):
        """Create only our own pj_ decision table; timestamps belong to MySQL."""
        if not self.shared:
            raise RuntimeError("Keputusan TP memerlukan database bersama.")
        if getattr(self, "_tp_assignment_table_ready", False):
            return
        self.shared.connection.cursor().execute("""
            CREATE TABLE IF NOT EXISTS pj_tp_assignments (
                assignment_key CHAR(64) NOT NULL PRIMARY KEY,
                identity_json LONGTEXT NOT NULL,
                tpid BIGINT NOT NULL,
                hierarchy_key CHAR(64) NOT NULL,
                created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                    ON UPDATE CURRENT_TIMESTAMP(6)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        self._tp_assignment_table_ready = True

    def load_saved_tp_assignments(self):
        if not self.shared:
            return []
        self.ensure_shared_tp_assignment_table()
        return [
            {
                "key": r[0],
                "identity": json.loads(r[1]),
                "tpid": int(r[2]),
                "hierarchy_key": r[3],
            }
            for r in self.shared.connection.cursor()
            .execute(
                "SELECT assignment_key,identity_json,tpid,hierarchy_key FROM pj_tp_assignments"
            )
            .fetchall()
        ]

    def store_tp_assignment(self, decision):
        self.ensure_shared_tp_assignment_table()
        self.shared.connection.cursor().execute(
            """
            INSERT INTO pj_tp_assignments
                (assignment_key,identity_json,tpid,hierarchy_key) VALUES (?,?,?,?)
            ON DUPLICATE KEY UPDATE tpid=VALUES(tpid),hierarchy_key=VALUES(hierarchy_key)
        """,
            decision["key"],
            json.dumps(decision["identity"], ensure_ascii=False),
            decision["tpid"],
            decision["hierarchy_key"],
        )

    def require_completed_report_for_tp_changes(self):
        if not self.count_rows(
            REPORT_TABLE,
            "tahun=" + str(self.period.year) + " AND bulan=" + str(self.period.month),
        ):
            raise ValueError("Tidak ada laporan tersimpan untuk periode yang dipilih.")

    def ensure_pending_changes_table(self):
        """Create once, before opening a transaction. MySQL DDL commits implicitly."""
        if getattr(self, "_pending_table_ready", False):
            return
        self.shared.connection.cursor().execute("""
            CREATE TABLE IF NOT EXISTS pj_report_pending (
                tahun INT NOT NULL, bulan INT NOT NULL, kind VARCHAR(10) NOT NULL,
                decision_key CHAR(64) NOT NULL, description TEXT NOT NULL,
                applied_run VARCHAR(64) NULL,
                created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                    ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY(tahun,bulan,kind,decision_key)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        self._pending_table_ready = True

    def record_pending_change(self, kind, key, description):
        # Re-editing a line replaces its pending choice, even after a failed export.
        self.shared.connection.cursor().execute(
            """
            INSERT INTO pj_report_pending(tahun,bulan,kind,decision_key,description)
            VALUES (?,?,?,?,?) ON DUPLICATE KEY UPDATE
            description=VALUES(description), applied_run=NULL, modified=CURRENT_TIMESTAMP(6)
        """,
            self.period.year,
            self.period.month,
            kind,
            key,
            description,
        )

    def pending_report_changes(self, year, month):
        self.ensure_pending_changes_table()
        rows = (
            self.shared.connection.cursor()
            .execute(
                """
            SELECT kind,decision_key,description FROM pj_report_pending
            WHERE tahun=? AND bulan=? ORDER BY modified DESC,decision_key
        """,
                int(year),
                int(month),
            )
            .fetchall()
        )
        return [
            {"kind": kind, "key": key, "description": label}
            for kind, key, label in rows
        ]

    def mark_applied_changes(self, panel_keys):
        """Stage acknowledgements at step 358. Publication clears only this run's keys."""
        pending = self.pending_report_changes(self.period.year, self.period.month)
        if not pending:
            return
        applied = {"PANEL": panel_keys, "TP": set()}
        if any(item["kind"] == "TP" for item in pending):
            rows = self.read_rows(
                "SELECT DISTINCT tahun,bulan,comid,disid,outid,TPID FROM ["
                + REPORT_TABLE
                + "] WHERE tahun=[pYear] AND bulan=[pMonth]"
            )
            missing = set()
            for row in rows:
                key, _ = outlet_assignment_identity(row)
                if row["TPID"]:
                    applied["TP"].add(key)
                else:
                    missing.add(key)
            applied["TP"] -= missing
        with self.local_transaction():
            cursor = self.shared.connection.cursor()
            for item in pending:
                run = (
                    self.database.namespace
                    if item["key"] in applied[item["kind"]]
                    else None
                )
                cursor.execute(
                    """
                    UPDATE pj_report_pending SET applied_run=?
                    WHERE tahun=? AND bulan=? AND kind=? AND decision_key=?
                """,
                    run,
                    self.period.year,
                    self.period.month,
                    item["kind"],
                    item["key"],
                )

    def list_report_rows_without_tp(self):
        """Find outlets with missing TP and count all unassigned sales lines."""
        if REPORT_TABLE not in {t.Name for t in self.database.TableDefs}:
            return []
        rows = self.read_rows(
            "SELECT tahun,bulan,comid,disid,outid,outlet,alamat,distributor,divisi_desc "
            "FROM [" + REPORT_TABLE + "] WHERE (TPID=0 OR TPID Is Null) "
            "AND tahun=[pYear] AND bulan=[pMonth]"
        )
        # The published rows remain unchanged. Hide only valid saved mappings.
        # Clearing a mapping in the outlet editor makes that outlet selectable again.
        pending = {
            item["key"]
            for item in self.pending_report_changes(self.period.year, self.period.month)
            if item["kind"] == "TP"
        }
        mapped = set()
        if pending:
            from relational_store import identifier

            structure = identifier(self.database.resolve("D_database_ql_tblstruktur"))
            report = identifier(self.database.resolve(REPORT_TABLE))
            mapped = {
                (int(c), int(o), str(d or "").strip())
                for c, o, d in self.shared.connection.cursor()
                .execute(
                    f"""SELECT DISTINCT r.comid,r.outid,r.divisi_desc FROM {report} r
                    JOIN pj_outlet_tp m ON m.comid=r.comid AND m.outid=r.outid
                     AND TRIM(m.division) COLLATE utf8mb4_unicode_ci=TRIM(r.divisi_desc) COLLATE utf8mb4_unicode_ci
                    JOIN pj_salesperson_directory p ON p.role='MR' AND p.person_id=m.tpid
                    JOIN {structure} s ON s.MRID=m.tpid
                    WHERE r.tahun=? AND r.bulan=? AND (r.TPID=0 OR r.TPID IS NULL)""",
                    self.period.year,
                    self.period.month,
                )
                .fetchall()
            }
        groups = {}
        for row in rows:
            key, identity = outlet_assignment_identity(row)
            if (
                key in pending
                and (
                    int(row["comid"]),
                    int(row["outid"]),
                    str(row["divisi_desc"] or "").strip(),
                )
                in mapped
            ):
                continue
            if key not in groups:
                groups[key] = {
                    **identity,
                    "key": key,
                    "outlet": row["outlet"],
                    "alamat": row["alamat"],
                    "distributor": row["distributor"],
                    "rows": 0,
                }
            groups[key]["rows"] += 1
        return sorted(
            groups.values(),
            key=lambda r: (str(r["outlet"]), str(r["distributor"]), str(r["outid"])),
        )

    def search_tp_hierarchy_candidates(self, search=""):
        """Search the actual hierarchy master, returning its complete chain."""
        rows = self.read_rows(
            "SELECT DISTINCT "
            + ",".join("[" + f + "]" for f in CHAIN_FIELDS)
            + " FROM D_database_ql_tblstruktur WHERE MRID>0"
        )
        terms = str(search).casefold().split()
        candidates = []
        for row in rows:
            text = " ".join(str(row[f] or "") for f in CHAIN_FIELDS).casefold()
            if all(term in text for term in terms):
                row["hierarchy_key"] = hierarchy_identity(row)
                candidates.append(row)
        return sorted(candidates, key=lambda r: (str(r["MRNAME"]), str(r["MRID"])))

    def apply_one_tp_assignment(self, decision, hierarchy):
        """Fill the full consistent chain, but only where the TP is still zero.

        The selected master can legitimately have no RM. In that case RM stays
        empty; we never invent an intermediate manager. Other hierarchy fields
        come from the same selected master row, keeping IDs and names together.
        """
        from sales_workflow import quote_identifier, sql_text

        identity = decision["identity"]
        tables = [
            t.Name
            for t in self.database.TableDefs
            if t.Name.startswith("C_REPORT_HARIAN_")
        ]
        people = self.read_rows(
            "SELECT SP FROM C_Sales_Person WHERE TPID=" + str(decision["tpid"])
        )
        from sales_workflow import normalize_sales_person_name

        sales_person = normalize_sales_person_name(people[0]["SP"] if people else None)
        changed = 0
        for table in tables:
            fields = {f.Name for f in self.database.TableDefs(table).Fields}
            if not set(KEY_FIELDS + ("TPID",)) <= fields:
                continue
            # ACE does not coerce a quoted Text criterion to every Number
            # subtype. Build literals using the inspected destination types.
            where = " AND ".join(
                quote_identifier(k)
                + (
                    " Is Null"
                    if v is None
                    else "="
                    + (
                        sql_text(v)
                        if self.database.TableDefs(table).Fields(k).Type in (10, 12)
                        else str(decimal.Decimal(v))
                    )
                )
                for k, v in identity.items()
            )
            updates = {
                "TPID": hierarchy["MRID"],
                "TP": hierarchy["MRNAME"],
                "Sales Person": sales_person,
            }
            for prefix in ("SPV", "DM", "AM", "RM", "SM", "GSM"):
                updates[prefix + "ID"] = hierarchy[prefix + "ID"]
                updates[prefix] = hierarchy[prefix + "NAME"]
            updates = {
                k: v.strip() if isinstance(v, str) else v
                for k, v in updates.items()
                if k in fields
            }
            updates = {
                k: canonical_identifier(v) if k.endswith("ID") and v is not None else v
                for k, v in updates.items()
            }
            assignments = ",".join(
                quote_identifier(k) + ("=Null" if v is None else "=" + sql_text(v))
                for k, v in updates.items()
            )
            self.database.Execute(
                "UPDATE "
                + quote_identifier(table)
                + " SET "
                + assignments
                + " WHERE (TPID=0 OR TPID Is Null) AND "
                + where,
                128,
            )
            if table == REPORT_TABLE:
                changed = int(self.database.RecordsAffected)
        return changed

    def apply_saved_tp_assignments(self):
        """Replay explicit outlet choices after processing recreates local tables."""
        candidates = {
            r["hierarchy_key"]: r for r in self.search_tp_hierarchy_candidates()
        }
        with self.local_transaction():
            for decision in self.load_saved_tp_assignments():
                hierarchy = candidates.get(decision["hierarchy_key"])
                if hierarchy and int(hierarchy["MRID"]) == decision["tpid"]:
                    self.apply_one_tp_assignment(decision, hierarchy)
                # A changed/removed hierarchy must be selected again by a user.

    def save_manual_tp_assignment(self, assignment_key, hierarchy_key):
        """Validate both selections again; never trust a client-supplied hierarchy."""
        with self.exclusive_processing_lease():
            self.require_completed_report_for_tp_changes()
            source = next(
                (
                    r
                    for r in self.list_report_rows_without_tp()
                    if r["key"] == assignment_key
                ),
                None,
            )
            hierarchy = next(
                (
                    r
                    for r in self.search_tp_hierarchy_candidates()
                    if r["hierarchy_key"] == hierarchy_key
                ),
                None,
            )
            if source is None or hierarchy is None:
                raise ValueError(
                    "Baris atau TP tidak tersedia lagi. Muat ulang dan pilih kembali."
                )
            if (
                not self.shared.connection.cursor()
                .execute(
                    "SELECT 1 FROM pj_salesperson_directory WHERE role='MR' AND person_id=?",
                    int(hierarchy["MRID"]),
                )
                .fetchone()
            ):
                raise ValueError("TP belum terdaftar di direktori salesperson.")
            decision = {
                "key": source["key"],
                "identity": {k: source[k] for k in KEY_FIELDS},
                "tpid": int(hierarchy["MRID"]),
                "hierarchy_key": hierarchy_key,
            }
            self.ensure_direct_outlet_tp_table()
            self.ensure_shared_tp_assignment_table()
            self.ensure_pending_changes_table()
            with self.local_transaction():
                self.save_direct_outlet_tp_for_blank(source, hierarchy)
                self.store_tp_assignment(decision)
                self.record_pending_change(
                    "TP",
                    assignment_key,
                    f"{source['outlet']} ({source['outid']}) → {hierarchy['MRNAME']} ({decision['tpid']})",
                )
                self.write_workflow_log(
                    "TP_ASSIGNMENT", json.dumps(decision, ensure_ascii=False)
                )
            return {"rows_saved": source["rows"]}

    def regenerate_reports_after_tp_assignment(self):
        """Re-export reports and rerun MKTQL/ERP without re-importing raw sales.

        Existing checkpoint handling preserves progress if an Excel file is
        locked or a tender decision is pending. The normal Continue button then
        resumes at the failed step with the same saved period and output folder.
        """
        with self.exclusive_processing_lease():
            self.require_completed_report_for_tp_changes()
            self.database.ensure_unpublished_workspace(regeneration=True)
            self.update_processing_state(
                next_step=358,
                status="REGENERATING",
                run_year=self.period.year,
                run_month=self.period.month,
            )
        return self.run_until_manual_input_or_completion()
