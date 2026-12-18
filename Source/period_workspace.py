"""Durable MySQL report periods and shared monthly salesperson structures."""

import datetime as dt
import hashlib
import json
from tp_assignment import CHAIN_FIELDS, REPORT_TABLE


class PeriodWorkspaceMixin:
    def archive_report_period(self):
        # Per-run typed tables already preserve each baseline and report version.
        # No repeated copies or JSON blobs are needed to retain previous months.
        return self.database.namespace

    def select_stored_report_period(self, year, month):
        from sales_workflow import ProcessingPeriod

        year, month = int(year), int(month)
        dt.date(year, month, 1)
        with self.exclusive_processing_lease():
            state = self.get_processing_state()
            if (int(state["run_year"]), int(state["run_month"])) != (year, month):
                if not self.restore_report_period_from_mysql(year, month):
                    raise ValueError(
                        "Belum ada hasil tersimpan untuk periode ini. Pilih periode yang sudah diproses."
                    )
            self.period = ProcessingPeriod(year, month, self.path.parent / "Output")
            self.database.period = self.period
            self.activate_monthly_structure(year, month)

    def load_monthly_structure(self, year, month):
        year, month = int(year), int(month)
        first = dt.date(year, month, 1)
        if not self.shared:
            raise ValueError("Struktur bulanan memerlukan database bersama.")
        cursor = self.shared.connection.cursor()
        cursor.execute("""CREATE TABLE IF NOT EXISTS pj_sales_structure_periods (
            tahun INT NOT NULL,bulan INT NOT NULL,rows_json LONGTEXT NOT NULL,
            created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
            PRIMARY KEY(tahun,bulan)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
        found = cursor.execute(
            "SELECT rows_json FROM pj_sales_structure_periods WHERE tahun=? AND bulan=?",
            year,
            month,
        ).fetchone()
        copied = None
        if found:
            rows = json.loads(found[0])
        else:
            previous = first - dt.timedelta(days=1)
            prior = cursor.execute(
                "SELECT rows_json FROM pj_sales_structure_periods WHERE tahun=? AND bulan=?",
                previous.year,
                previous.month,
            ).fetchone()
            if prior:
                rows = json.loads(prior[0])
                copied = f"{previous.year}-{previous.month:02d}"
            else:
                rows = self.search_tp_hierarchy_candidates()
                people = {
                    int(x["TPID"]): x["SP"]
                    for x in self.read_rows("SELECT TPID,SP FROM C_Sales_Person")
                }
                rows = [
                    {
                        **{k: x[k] for k in CHAIN_FIELDS},
                        "SP": people.get(int(x["MRID"]), ""),
                    }
                    for x in rows
                ]
                cursor.execute(
                    "INSERT IGNORE INTO pj_sales_structure_periods (tahun,bulan,rows_json) VALUES (?,?,?)",
                    previous.year,
                    previous.month,
                    json.dumps(rows, default=str),
                )
                copied = f"{previous.year}-{previous.month:02d} (master awal)"
            cursor.execute(
                "INSERT IGNORE INTO pj_sales_structure_periods (tahun,bulan,rows_json) VALUES (?,?,?)",
                year,
                month,
                json.dumps(rows, default=str),
            )
            rows = json.loads(
                cursor.execute(
                    "SELECT rows_json FROM pj_sales_structure_periods WHERE tahun=? AND bulan=?",
                    year,
                    month,
                ).fetchone()[0]
            )
        if any("divid" not in row for row in rows):
            metadata = {
                int(x[0]): (x[1], x[2])
                for x in cursor.execute(
                    "SELECT MRID,divid,`desc` FROM "
                    + self.shared.guarded_table("D_database_ql_tblstruktur")
                ).fetchall()
                if x[0] is not None
            }
            for row in rows:
                extras = metadata.get(int(float(row["MRID"])), (None, None))
                row.setdefault("divid", extras[0])
                row.setdefault("desc", extras[1])
            cursor.execute(
                "UPDATE pj_sales_structure_periods SET rows_json=? WHERE tahun=? AND bulan=?",
                json.dumps(rows, default=str),
                year,
                month,
            )
        return {"year": year, "month": month, "rows": rows, "copied_from": copied}

    def save_monthly_structure_row(
        self, year, month, row, reason="", expected_version=None
    ):
        with self.exclusive_processing_lease():
            result = self.load_monthly_structure(year, month)
            self.ensure_salesperson_directory()
            reason = str(reason or "").strip()
            if not reason or len(reason) > 500:
                raise ValueError(
                    "Isi alasan perubahan struktur (maksimum 500 karakter)."
                )
            from salesperson_directory import version

            if expected_version != version(result["rows"]):
                raise ValueError(
                    "Struktur sudah berubah di PC lain. Muat ulang sebelum menyimpan."
                )
            clean = {k: row.get(k) for k in CHAIN_FIELDS + ("SP", "divid", "desc")}
            for key in CHAIN_FIELDS:
                value = clean[key]
                if key.endswith("ID"):
                    if value in (None, ""):
                        clean[key] = None
                    else:
                        from sales_workflow import exact_identifier

                        clean[key] = exact_identifier(value)
                elif value is not None:
                    clean[key] = str(value).strip()
            clean["divid"] = (
                exact_identifier(clean["divid"])
                if clean["divid"] not in (None, "")
                else None
            )
            for field in ("SP", "desc"):
                clean[field] = str(clean[field] or "").strip()
                if len(clean[field]) > 255:
                    raise ValueError("Nilai " + field + " melebihi 255 karakter.")
            if not clean["MRID"] or not clean["MRNAME"]:
                raise ValueError("TPID dan nama TP wajib diisi.")
            directory = {
                (x["role"], int(x["person_id"])): x["person_name"]
                for x in self.search_salesperson_directory()
            }
            for role in ("MR", "SPV", "DM", "AM", "RM", "SM", "GSM"):
                identifier = clean[role + "ID"]
                if identifier:
                    if (role, identifier) not in directory:
                        raise ValueError(
                            "ID "
                            + role
                            + " belum terdaftar. Tambahkan nama di direktori terlebih dahulu."
                        )
                    clean[role + "NAME"] = directory[(role, identifier)]
                elif clean[role + "NAME"]:
                    raise ValueError("Pilih ID yang sesuai dengan nama " + role + ".")
            rows = [
                x for x in result["rows"] if int(float(x["MRID"])) != clean["MRID"]
            ] + [clean]
            connection = self.shared.connection
            connection.autocommit = False
            try:
                cursor = connection.cursor()
                current = cursor.execute(
                    "SELECT rows_json FROM pj_sales_structure_periods WHERE tahun=? AND bulan=? FOR UPDATE",
                    int(year),
                    int(month),
                ).fetchone()
                if version(json.loads(current[0])) != expected_version:
                    raise ValueError("Struktur berubah. Muat ulang.")
                cursor.execute(
                    "UPDATE pj_sales_structure_periods SET rows_json=? WHERE tahun=? AND bulan=?",
                    json.dumps(rows),
                    int(year),
                    int(month),
                )
                before = next(
                    (
                        x
                        for x in result["rows"]
                        if int(float(x["MRID"])) == clean["MRID"]
                    ),
                    None,
                )
                self.record_salesperson_history(
                    "STRUCTURE_EDIT" if before else "STRUCTURE_ADD",
                    year,
                    month,
                    "MR",
                    clean["MRID"],
                    before,
                    clean,
                    reason,
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.autocommit = True
            return True

    def activate_monthly_structure(self, year, month):
        rows = self.load_monthly_structure(year, month)["rows"]
        signature = hashlib.sha256(
            json.dumps(rows, sort_keys=True, default=str).encode()
        ).hexdigest()
        if getattr(self, "_active_structure_signature", None) == (
            year,
            month,
            signature,
        ):
            return
        with self.local_transaction():
            self.database.Execute("DELETE FROM D_database_ql_tblstruktur", 128)
            self.database.Execute("DELETE FROM C_Sales_Person", 128)
            for row in rows:
                values = {k: row.get(k) for k in CHAIN_FIELDS + ("divid", "desc")}
                # JSON identifiers remain exact integers, not decimal strings.
                for k in CHAIN_FIELDS:
                    if k.endswith("ID") and values[k] is not None:
                        values[k] = int(float(values[k]))
                self.insert_local_record("D_database_ql_tblstruktur", values)
                self.insert_local_record(
                    "C_Sales_Person",
                    {
                        "TPID": values["MRID"],
                        "Nama Sales": values["MRNAME"],
                        "SP": row.get("SP", ""),
                    },
                )

        self._active_structure_signature = (year, month, signature)

    def refresh_report_structure(self):
        """Update names and IDs together for TPs already assigned in the report."""
        from sales_workflow import quote_identifier

        tables = [
            t.Name
            for t in self.database.TableDefs
            if t.Name.startswith("C_REPORT_HARIAN_")
            and "TPID" in {f.Name for f in t.Fields}
        ]
        with self.local_transaction():
            for table in tables:
                fields = {f.Name for f in self.database.TableDefs(table).Fields}
                mapping = {"TP": "MRNAME"}
                for level in ("SPV", "DM", "AM", "RM", "SM", "GSM"):
                    mapping[level] = level + "NAME"
                    mapping[level + "ID"] = level + "ID"
                sets = ",".join(
                    "r." + quote_identifier(k) + "=s." + quote_identifier(v)
                    for k, v in mapping.items()
                    if k in fields
                )
                self.database.Execute(
                    "UPDATE ["
                    + table
                    + "] AS r INNER JOIN D_database_ql_tblstruktur AS s ON r.TPID=s.MRID SET "
                    + sets,
                    128,
                )

    def publish_verified_results_to_mysql(self):
        """Atomically publish a complete run; failed runs never replace it."""
        state = self.get_processing_state()
        self.ensure_pending_changes_table()
        with self.local_transaction():
            cursor = self.shared.connection.raw.cursor()
            cursor.execute(
                "UPDATE pj_process_runs SET status=?,tahun=?,bulan=? WHERE namespace=?",
                state["status"],
                self.period.year,
                self.period.month,
                self.database.namespace,
            )
            if state["status"] == "COMPLETE":
                cursor.execute(
                    "DELETE FROM pj_report_pending WHERE tahun=? AND bulan=? AND applied_run=?",
                    self.period.year, self.period.month, self.database.namespace,
                )
                cursor.execute(
                    "INSERT INTO pj_report_periods(tahun,bulan,run_id) VALUES(?,?,?) ON DUPLICATE KEY UPDATE run_id=VALUES(run_id)",
                    self.period.year,
                    self.period.month,
                    self.database.namespace,
                )
        return {
            "namespace": self.database.namespace,
            "storage": "fixed_typed_mysql_tables",
        }

    def restore_report_period_from_mysql(self, year, month):
        row = (
            self.shared.connection.cursor()
            .execute(
                "SELECT namespace FROM pj_process_runs WHERE tahun=? AND bulan=? AND status='COMPLETE' ORDER BY created DESC LIMIT 1",
                int(year),
                int(month),
            )
            .fetchone()
        )
        if not row:
            return False
        self.database.use_workspace(row[0])
        return True
