"""Direct company/outlet/division -> TP mappings, independent of report month.

Sector remains available for other classification rules but never determines
TP in this path. Panel allocations are applied afterward and remain explicit.
"""

import collections
import datetime as dt
from tp_assignment import canonical_identifier


def select_latest_direct_mappings(rows, valid_ids):
    """Collapse duplicate imports by newest valid change, not fetch order."""
    groups = collections.defaultdict(list)
    for company, outlet, division, tpid, modified, created in rows:
        groups[(int(company), int(outlet), str(division).strip().upper())].append(
            (int(tpid), modified or dt.datetime.min, created or dt.datetime.min)
        )
    result = []
    for key, records in groups.items():
        eligible = [row for row in records if row[0] in valid_ids and row[0] > 0]
        if not eligible:
            result.append((*key, 0))
            continue
        latest = max((row[1], row[2]) for row in eligible)
        people = {row[0] for row in eligible if (row[1], row[2]) == latest}
        result.append((*key, next(iter(people)) if len(people) == 1 else 0))
    return result


class DirectOutletTPMixin:
    def ensure_direct_outlet_tp_table(self):
        if getattr(self, "_direct_outlet_tp_ready", False):
            return
        self.shared.connection.cursor().execute(
            """CREATE TABLE IF NOT EXISTS pj_outlet_tp (
            comid BIGINT NOT NULL,outid BIGINT NOT NULL,
            division VARCHAR(80) NOT NULL,tpid BIGINT NOT NULL,source VARCHAR(40) NOT NULL,
            created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
            PRIMARY KEY(comid,outid,division),INDEX pj_direct_tp(tpid)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
        )
        self._direct_outlet_tp_ready = True

    def seed_direct_outlet_tp(self):
        """One-time conservative bootstrap from existing original report values.

        A group with more than one existing TP is not guessed. Explicit legacy
        Outlet Blanks choices are preserved, while Panel shares stay separate.
        Existing direct rows always win; no Sector lookup occurs here.
        """
        self.ensure_direct_outlet_tp_table()
        candidates = {
            r["hierarchy_key"]: r for r in self.search_tp_hierarchy_candidates()
        }
        old = {
            tuple(
                str(x["identity"].get(k))
                for k in ("tahun", "bulan", "comid", "disid", "outid")
            ): x
            for x in self.load_saved_tp_assignments()
        }
        groups = collections.defaultdict(set)
        for row in self.panel_original_rows():
            key = (
                int(row["comid"]),
                int(row["outid"]),
                str(row["divisi_desc"] or "").strip(),
            )
            tpid = int(row["TPID"] or 0)
            previous = old.get(
                tuple(
                    canonical_identifier(row[k])
                    for k in ("tahun", "bulan", "comid", "disid", "outid")
                )
            )
            if previous and previous["hierarchy_key"] in candidates:
                tpid = previous["tpid"]
            if tpid > 0:
                groups[key].add(tpid)
            else:
                groups[key]
        count = 0
        ambiguous = 0
        unassigned = 0
        for key, people in groups.items():
            if len(people) == 1:
                self.shared.connection.cursor().execute(
                    "INSERT IGNORE INTO pj_outlet_tp (comid,outid,division,tpid,source) VALUES (?,?,?,?,?)",
                    *key,
                    next(iter(people)),
                    "bootstrap_existing_report"
                )
                count += 1
            else:
                source = "ambiguous_review" if people else "needs_manual_tp"
                self.shared.connection.cursor().execute(
                    "INSERT IGNORE INTO pj_outlet_tp (comid,outid,division,tpid,source) VALUES (?,?,?,?,?)",
                    *key,
                    0,
                    source
                )
                if people:
                    ambiguous += 1
                else:
                    unassigned += 1
        return {
            "unambiguous_groups": count,
            "ambiguous_groups": ambiguous,
            "unassigned_groups": unassigned,
        }

    def load_direct_outlet_tp(self):
        """Latest change wins, regardless of report month; PK prevents duplicates.

        The defensive grouping also handles an imported table whose unique key
        was removed externally. Equally recent conflicting rows stay unassigned.
        """
        self.ensure_direct_outlet_tp_table()
        rows = (
            self.shared.connection.cursor()
            .execute(
                "SELECT comid,outid,division,tpid,modified,created FROM pj_outlet_tp ORDER BY modified DESC,created DESC"
            )
            .fetchall()
        )
        valid_ids = {
            int(row[0])
            for row in self.shared.connection.cursor()
            .execute("SELECT person_id FROM pj_salesperson_directory WHERE role='MR'")
            .fetchall()
        }
        return select_latest_direct_mappings(rows, valid_ids)

    def save_direct_outlet_tp_for_blank(self, source, hierarchy):
        """A manual blank-outlet choice becomes the direct global mapping."""
        self.ensure_direct_outlet_tp_table()
        rows = self.read_rows(
            "SELECT DISTINCT divisi_desc FROM C_REPORT_HARIAN_QL_BEF_GP_Ecatnull WHERE tahun=[pYear] AND bulan=[pMonth] AND comid=[pCompany] AND outid=[pOutlet] AND (TPID=0 OR TPID Is Null)",
            {"pCompany": int(source["comid"]), "pOutlet": int(source["outid"])},
        )
        for row in rows:
            self.shared.connection.cursor().execute(
                """INSERT INTO pj_outlet_tp
                (comid,outid,division,tpid,source) VALUES (?,?,?,?,?)
                ON DUPLICATE KEY UPDATE tpid=VALUES(tpid),source=VALUES(source)""",
                int(source["comid"]),
                int(source["outid"]),
                str(row["divisi_desc"] or "").strip(),
                int(hierarchy["MRID"]),
                "manual_outlet_blanks",
            )

    def apply_direct_outlet_tp(self, tables=None):
        """Assign the complete TP chain with one indexed update per dataset.

        Empty/departed TP mappings clear the chain. No Sector fallback occurs.
        The update does not touch quantities, financial amounts or line IDs.
        """
        from relational_store import identifier
        from sales_workflow import normalize_sales_person_name

        self.ensure_direct_outlet_tp_table()
        structure = identifier(self.database.resolve("D_database_ql_tblstruktur"))
        people = self.read_rows("SELECT TPID,SP FROM C_Sales_Person")
        labels = {
            int(row["TPID"]): normalize_sales_person_name(row["SP"])
            for row in people
            if row["TPID"] is not None
        }
        selection = " UNION ALL ".join(
            "SELECT ? AS tpid,? AS sales_person" for _ in labels
        )
        parameters = [value for key, name in labels.items() for value in (key, name)]
        if not selection:
            selection = "SELECT 0 AS tpid,'BLANK_QL2' AS sales_person"
        tables = tables or [
            t.Name
            for t in self.database.TableDefs
            if t.Name.startswith("C_REPORT_HARIAN_")
        ]
        with self.local_transaction():
            for table in tables:
                fields = {f.Name for f in self.database.TableDefs(table).Fields}
                tp = (
                    "TPID" if "TPID" in fields else "MRID" if "MRID" in fields else None
                )
                name = "TP" if "TP" in fields else "MR"
                if (
                    not tp
                    or not {"tahun", "bulan", "comid", "outid", "divisi_desc"} <= fields
                ):
                    continue
                updates = {tp: "COALESCE(s.MRID,0)", name: "s.MRNAME"}
                schema = {
                    field["name"]: field for field in self.database.schemas[table]
                }
                for level in ("SPV", "DM", "AM", "RM", "SM", "GSM"):
                    if level in fields:
                        updates[level] = "s." + level + "NAME"
                    if level + "ID" in fields:
                        expression = "s." + level + "ID"
                        # Some retained layouts declare hierarchy IDs as text.
                        # Keep canonical integer text so regional joins still
                        # match "74" rather than the decimal string "74.000...".
                        if schema[level + "ID"]["type"] in (10, 12):
                            expression = (
                                "CAST(CAST(" + expression + " AS SIGNED) AS CHAR)"
                            )
                        updates[level + "ID"] = expression
                if "Sales Person" in fields:
                    updates["Sales Person"] = (
                        "CASE WHEN s.MRID IS NULL THEN 'BLANK_QL2' ELSE COALESCE(p.sales_person,'BLANK_QL2') END"
                    )
                sql = (
                    "UPDATE "
                    + identifier(self.database.resolve(table))
                    + """ AS r
                    LEFT JOIN pj_outlet_tp m ON m.comid=r.comid AND m.outid=r.outid
                        AND TRIM(m.division) COLLATE utf8mb4_unicode_ci=TRIM(r.divisi_desc) COLLATE utf8mb4_unicode_ci
                    LEFT JOIN pj_salesperson_directory d ON d.role='MR' AND d.person_id=m.tpid
                    LEFT JOIN """
                    + structure
                    + " AS s ON s.MRID=d.person_id AND m.tpid>0 "
                )
                sql += "LEFT JOIN (" + selection + ") p ON p.tpid=s.MRID SET "
                sql += ",".join(
                    "r." + identifier(field) + "=" + value
                    for field, value in updates.items()
                )
                sql += " WHERE r.tahun=? AND r.bulan=? AND r.nomor_faktur IS NOT NULL"
                self.shared.connection.cursor().execute(
                    sql, *parameters, self.period.year, self.period.month
                )
