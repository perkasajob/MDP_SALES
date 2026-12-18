"""Sales workflow implemented entirely in Python and the dedicated MySQL schema.

The browser worker owns one database connection. Work tables have generated
per-run names; shared masters and explicit user decisions stay in MySQL.
The rule compiler preserves the verified financial conventions while native
joins, bulk operations and lazy input loading replace Office automation.
"""

from __future__ import annotations
import collections
import contextlib
import datetime as dt
import decimal
import json
import os
import pathlib
import re
import shutil
import tempfile
import uuid
import functools
import sqlite3
import pickle
from dataclasses import dataclass
from typing import Callable
from fixed_store import RelationalDatabase
from bootstrap import ROOT
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from shared_store import SharedStore
from tp_assignment import TPAssignmentMixin
from sales_panel import SalesPanelMixin
from period_workspace import PeriodWorkspaceMixin
from outlet_matching_editor import OutletMatchingEditorMixin
from direct_outlet_tp import DirectOutletTPMixin
from salesperson_directory import SalespersonDirectoryMixin
from outlet_tp_editor import OutletTPEditorMixin

DECIMAL = decimal.Decimal
DIVISION_TRANSFERS = {
    72: "A_SALES_ALL_DIVISI_1_TO_2",
    73: "A_SALES_ALL_DIVISI_4_TO_20",
    74: "A_SALES_ALL_DIVISI_3",
}


class UserInputRequired(Exception):
    """A deliberate pause: no automatic fuzzy outlet/product choice is allowed."""

    def __init__(self, kind):
        self.kind = kind


@dataclass(frozen=True)
class ProcessingPeriod:
    year: int
    month: int
    output_folder: pathlib.Path

    def validate(self):
        if not 1900 <= self.year <= 9999 or not 1 <= self.month <= 12:
            raise ValueError("Tahun/bulan tidak valid.")
        if not self.output_folder.is_absolute():
            raise ValueError("Gunakan lokasi folder lengkap.")
        self.output_folder.mkdir(parents=True, exist_ok=True)
        # Verify write access before any business data is changed.
        with tempfile.NamedTemporaryFile(
            dir=self.output_folder, prefix="~write_check_", delete=True
        ):
            pass


def quote_identifier(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def normalize_legacy_xlsx_relationships(path):
    """Use relative ZIP relationship targets required by the unchanged PHPExcel.

    Its old reader mishandles /xl/worksheet targets. Normalize only internal
    workbook relationships; all cell data, styles and worksheets stay intact.
    """
    import zipfile
    import posixpath
    from xml.dom import minidom

    temporary = pathlib.Path(str(path) + ".compat")
    member = "xl/_rels/workbook.xml.rels"
    namespace = "http://schemas.openxmlformats.org/package/2006/relationships"
    with zipfile.ZipFile(path) as original, zipfile.ZipFile(temporary, "w") as updated:
        for entry in original.infolist():
            data = original.read(entry.filename)
            if entry.filename == member:
                document = minidom.parseString(data)
                for relationship in document.getElementsByTagNameNS(
                    namespace, "Relationship"
                ):
                    target = relationship.getAttribute("Target")
                    if (
                        target.startswith("/")
                        and relationship.getAttribute("TargetMode") != "External"
                    ):
                        relationship.setAttribute(
                            "Target", posixpath.relpath(target.lstrip("/"), "xl")
                        )
                data = document.toxml(encoding="utf-8")
                document.unlink()
            updated.writestr(entry, data)
    os.replace(temporary, path)


def normalize_sales_person_name(value):
    """Keep a single uppercase suffix; missing/sentinel values use BLANK_QL2."""
    base = re.sub(r"(?:_QL2)+$", "", str(value or "").strip(), flags=re.I).strip()
    if base.upper() in ("", "BLANK", "NOSALES", "N/A", "NONE", "NULL", "0", "-"):
        return "BLANK_QL2"
    return base + "_QL2"


def iter_deterministic_report_rows(recordset, field_names, output_folder):
    """Sort exact row values consistently across PCs, using bounded local storage.

    Implicit database row order depends on indexes and insertion history.
    A temporary SQLite spool orders by business keys and every remaining value,
    without dropping duplicate lines or loading the whole report into memory.
    Pickle stores only values produced by our own database cursor in this private
    temporary folder; no uploaded or external pickle files are ever loaded.
    """
    names = [n.lower() for n in field_names]
    preferred = (
        "tanggal_faktur",
        "customer's purchase order date",
        "nomor_faktur",
        "customer's purchase order",
        "proid",
        "item (items)",
        "comid",
        "disid",
        "outid",
        "customer",
        "slhid",
    )
    positions = [names.index(name) for name in preferred if name in names]
    positions += [i for i in range(len(names)) if i not in positions]

    def component(value):
        if value is None:
            return [0, ""]
        if isinstance(value, bool):
            return [2, "1" if value else "0"]
        if isinstance(value, (dt.date, dt.datetime)):
            return [1, value.isoformat()]
        if isinstance(value, (int, float, DECIMAL)):
            return [2, format(DECIMAL(str(value)).normalize(), "f")]
        return [3, str(value)]

    with tempfile.TemporaryDirectory(
        prefix="~report_sort_", dir=output_folder
    ) as folder:
        connection = sqlite3.connect(str(pathlib.Path(folder) / "rows.sqlite"))
        try:
            connection.execute(
                "CREATE TABLE report_rows (sort_key TEXT COLLATE BINARY,payload BLOB)"
            )
            while not recordset.EOF:
                batch = []
                for row in zip(*recordset.GetRows(500)):
                    # Normalize date subclasses to standard calendar values
                    # before storing this private temporary spool.
                    row = tuple(
                        (
                            dt.datetime(
                                v.year,
                                v.month,
                                v.day,
                                v.hour,
                                v.minute,
                                v.second,
                                v.microsecond,
                            )
                            if isinstance(v, dt.datetime)
                            else v
                        )
                        for v in row
                    )
                    key = json.dumps(
                        [component(row[i]) for i in positions],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    batch.append((key, pickle.dumps(row, protocol=5)))
                if not batch:
                    break
                connection.executemany("INSERT INTO report_rows VALUES (?,?)", batch)
            connection.commit()
            for (payload,) in connection.execute(
                "SELECT payload FROM report_rows ORDER BY sort_key"
            ):
                yield pickle.loads(payload)
        finally:
            connection.close()


def sql_text(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def exact_identifier(value) -> int:
    """Keep 15-digit IDs exact; browser requests transmit them as strings, not floats."""
    number = DECIMAL(str(value))
    if (
        not number.is_finite()
        or number != number.to_integral_value()
        or not 0 <= number <= 999999999999999
    ):
        raise ValueError("ID tidak valid.")
    return int(number)


def require_exclusive_decision(method):
    """Manual saves share the run lock, including across two app instances."""

    @functools.wraps(method)
    def guarded(workflow, *args, **kwargs):
        with workflow.exclusive_processing_lease():
            return method(workflow, *args, **kwargs)

    return guarded


class SalesWorkflow(
    TPAssignmentMixin,
    SalesPanelMixin,
    PeriodWorkspaceMixin,
    OutletMatchingEditorMixin,
    DirectOutletTPMixin,
    SalespersonDirectoryMixin,
    OutletTPEditorMixin,
):
    """Own one isolated MySQL workspace, checkpoints, and manual decisions."""

    def __init__(self, database_path=None, report_progress=None):
        self.path = ROOT / "database.json"
        self.report_progress = report_progress or (lambda value: None)
        self.shared = SharedStore(ROOT)
        self.database = RelationalDatabase(self.shared, ROOT)
        self.period = self.get_saved_processing_period()
        self.database.period = self.period

    def close(self):
        self.shared.close()

    def assert_isolated_mysql_workspace(self):
        # Every work name is generated by the registry inside the dedicated schema.
        if self.shared.settings["database"] != "pj_sales_quantum_v2":
            raise RuntimeError("V2 work cannot write the original database.")
        self.database.period = self.period

    def read_rows(self, sql, values=None):
        """Bind parameters rather than interpolating user names/codes into SQL."""
        query = self.database.CreateQueryDef("", sql)
        self.bind_query_parameters(query, values)
        recordset = query.OpenRecordset(4)
        try:
            names = [f.Name for f in recordset.Fields]
            result = []
            while not recordset.EOF:
                result.append(dict(zip(names, [f.Value for f in recordset.Fields])))
                recordset.MoveNext()
            return result
        finally:
            recordset.Close()
            query.Close()

    def bind_query_parameters(self, query, values=None):
        query.bind_values(values or {})
        values = {str(k).strip("[]").casefold(): v for k, v in (values or {}).items()}
        for parameter in query.Parameters:
            name = parameter.Name.strip("[]").lower()
            if name in values:
                parameter.Value = values[name]
            elif name == "pyear":
                parameter.Value = self.period.year
            elif name == "pmonth":
                parameter.Value = self.period.month
            else:
                raise RuntimeError(f"Parameter SQL belum diisi: {parameter.Name}")

    def execute_parameterized_sql(self, sql, values=None):
        query = self.database.CreateQueryDef("", sql)
        try:
            self.bind_query_parameters(query, values)
            query.Execute(128)
            return int(query.RecordsAffected)
        finally:
            query.Close()

    def count_rows(self, table, condition=""):
        rows = self.read_rows(
            "SELECT Count(*) AS n FROM "
            + quote_identifier(table)
            + (" WHERE " + condition if condition else "")
        )
        return int(rows[0]["n"])

    def update_processing_state(self, **fields):
        self.get_processing_state()
        if "output_folder" in fields:
            folder = pathlib.Path(fields["output_folder"])
            try:
                fields["output_folder"] = str(folder.relative_to(self.path.parent))
            except ValueError:
                pass
        self.shared.connection.cursor().execute(
            "UPDATE `"
            + self.database.resolve("WFState")
            + "` SET "
            + ",".join("`" + name + "`=?" for name in fields)
            + " WHERE id=1",
            *fields.values(),
        )
        self._state.update(fields)

    def get_processing_state(self):
        if getattr(self, "_state_namespace", None) != self.database.namespace:
            self._state = self.read_rows("SELECT * FROM WFState WHERE id=1")[0]
            self._state_namespace = self.database.namespace
        return dict(self._state)

    def get_saved_processing_period(self):
        state = self.get_processing_state()
        today = dt.date.today()
        folder = pathlib.Path(state["output_folder"] or "Output")
        if not folder.is_absolute():
            folder = self.path.parent / folder
        return ProcessingPeriod(
            int(state["run_year"] or today.year),
            int(state["run_month"] or today.month),
            folder,
        )

    def write_workflow_log(self, status, detail):
        # One shared append-only journal, rather than local and remote duplicates.
        self.shared.append_workflow_event(
            self.get_processing_state(), status, str(detail)
        )

    @contextlib.contextmanager
    def local_transaction(self):
        connection = self.shared.connection
        if not connection.autocommit:
            yield
            return
        connection.autocommit = False
        try:
            yield
            connection.commit()
        except BaseException:
            # PyMySQL closes its socket on read timeout. Cleanup on a dead
            # connection would mask the original error with InterfaceError.
            if connection.open:
                connection.rollback()
            raise
        finally:
            if connection.open:
                connection.autocommit = True

    @contextlib.contextmanager
    def exclusive_processing_lease(self):
        if getattr(self, "_lease_depth", 0):
            self._lease_depth += 1
            try:
                yield
            finally:
                self._lease_depth -= 1
            return
        with self.shared.processing_lock():
            self.database.connection = self.shared.connection
            self._lease_depth = 1
            try:
                yield
            finally:
                self._lease_depth = 0

    def _run_ordered_workflow(self, period=None):
        """Run the same ordered stages, saving the next step only after success."""
        with self.exclusive_processing_lease():
            state = self.get_processing_state()
            saved_period = self.get_saved_processing_period()
            requested_period = period or saved_period
            requested_period.validate()
            period_changed = (requested_period.year, requested_period.month) != (
                saved_period.year,
                saved_period.month,
            )
            # A failed December run must not silently ignore a November
            # selection. Its caches contain December, so restart at the source
            # snapshot rather than resuming the old validation checkpoint.
            restart_failed_period = state["status"] == "FAILED" and period_changed
            if period_changed and state["status"] not in (
                "READY",
                "COMPLETE",
                "FAILED",
            ):
                raise ValueError(
                    f"Proses tersimpan masih untuk {saved_period.month:02d}/{saved_period.year}. "
                    "Pilih periode tersebut untuk melanjutkan pilihan yang tertunda."
                )
            if state["status"] in ("READY", "COMPLETE") or restart_failed_period:
                # Fail before archiving, deleting caches or replacing state.
                if self.shared:
                    self.shared.require_apl_source_for_period(requested_period)
                if self.count_rows(
                    "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull",
                    "tahun="
                    + str(self.period.year)
                    + " AND bulan="
                    + str(self.period.month),
                ):
                    self.archive_report_period()
                self.period = requested_period
                self.update_processing_state(
                    next_step=1,
                    status="RUNNING",
                    run_id=dt.datetime.now().strftime("PY_%Y%m%d_%H%M%S"),
                    run_year=self.period.year,
                    run_month=self.period.month,
                    output_folder=str(self.period.output_folder),
                )
            else:
                # Resume the saved period/folder, never silently switch month in
                # the middle of a partially completed accounting workflow.
                self.period = self.get_saved_processing_period()
                self.period.validate()
                self.update_processing_state(status="RUNNING")
            try:
                self.assert_isolated_mysql_workspace()
                steps = self.read_rows(
                    "SELECT * FROM WFSteps WHERE seq>="
                    + str(self.get_processing_state()["next_step"])
                    + " ORDER BY seq"
                )
                for step in steps:
                    if self.shared:
                        self.shared.assert_processing_lock()
                    self.report_progress(
                        {
                            "status": "RUNNING",
                            "step": step["seq"],
                            "phase": step["phase"],
                            "detail": step["target"] or step["kind"],
                        }
                    )
                    self.write_workflow_log(
                        "START",
                        f"{step['phase']}: {step['kind']} {step['target'] or ''}",
                    )
                    with self.atomic_processing_step(step):
                        self.execute_workflow_step(step)
                        self.update_processing_state(next_step=int(step["seq"]) + 1)
                    self.write_workflow_log("DONE", step["phase"] + ": " + step["kind"])
                self.archive_report_period()
                self.update_processing_state(status="COMPLETE")
                if self.shared:
                    self.publish_verified_results_to_mysql()
                self.report_progress(
                    {
                        "status": "COMPLETE",
                        "step": self.get_processing_state()["next_step"],
                        "phase": "Selesai",
                        "detail": str(
                            self.period.output_folder / "REPORT_HARIAN_QL.xlsx"
                        ),
                    }
                )
            except UserInputRequired as pause:
                self.update_processing_state(status="WAITING_" + pause.kind.upper())
                self.report_progress(
                    {
                        "status": "WAITING_" + pause.kind.upper(),
                        "phase": "Pilihan pengguna diperlukan",
                        "detail": "Pilih pasangan yang sesuai, lalu lanjutkan.",
                    }
                )
            except Exception as error:
                try:
                    self.update_processing_state(status="FAILED")
                    self.write_workflow_log("FAILED", str(error))
                except Exception:
                    # The local log is written first. A disconnected MySQL
                    # audit sink must not replace the original processing error.
                    pass
                self.report_progress({"status": "FAILED", "detail": str(error)})
                raise
        return self.get_processing_state()

    def execute_workflow_step(self, step):
        self.assert_isolated_mysql_workspace()
        kind, target = step["kind"], step["target"]
        if int(step["seq"]) == 358:
            if self.shared:
                self.activate_monthly_structure(self.period.year, self.period.month)
            self.prepare_panel_sources()
            if self.shared:
                self.apply_direct_outlet_tp()
            else:
                self.apply_saved_tp_assignments()
            applied_panel = self.apply_panel_allocations()
            if self.shared:
                self.refresh_report_structure()
                self.mark_applied_changes(applied_panel)
        # GP is the ERP input. Rebuild it from the complete current snapshot,
        # including NONREGULER, before its first export (legacy step 359).
        if int(step["seq"]) == 359:
            self.prepare_complete_gp_report()
        if kind == "export" and not self.shared.settings.get(
            "diagnostic_exports", False
        ):
            # Preserve the eight business exports; optional legacy regional and
            # intermediate workbooks are no longer written on every run.
            if (
                not target.startswith(("U_", "E_"))
                and target != "C_REPORT_HARIAN_QL_GP"
            ):
                return
        if kind == "import_workbook":
            self.import_generated_workbook(target, step["arg0"])
        elif kind == "snapshot":
            self.load_selected_month_sources()
        elif kind == "query":
            self.execute_saved_query(target)
            if target == "E_0009_Append_Data_Customer" and self.shared:
                self.shared.publish_new_customers(self)
        elif kind == "sql":
            self.database.Execute(step["arg0"], 128)
        elif kind == "delete_table":
            tables = {t.Name.casefold(): t.Name for t in self.database.TableDefs}
            if target.casefold() in tables:
                self.database.TableDefs.Delete(tables[target.casefold()])
        elif kind == "append_table":
            self.append_division_rows_once(target, step["arg0"], int(step["seq"]))
        elif kind == "validate_month":
            self.validate_apl_transfer_counts()
        elif kind == "product_gate":
            self.pause_for_unmapped_products()
        elif kind == "outlet_gate":
            if self.count_rows("D_auto_sales_temp_matching_outlet"):
                raise UserInputRequired("outlet")
        elif kind == "assign_sales_ids":
            self.replace_selected_sales_and_assign_ids()
        elif kind == "clear_sales_period":
            for table in ("D_otcsql_dbo_tblsales_se", "D_dbase_gtr_tblsales_gtr"):
                self.database.Execute(
                    f"DELETE FROM [{table}] WHERE tahun={self.period.year} AND bulan={self.period.month}",
                    128,
                )
        elif kind == "export":
            destination = (
                self.period.output_folder / step["arg1"]
                if target.startswith(("U_", "E_"))
                else self.resolve_export_path(step["arg1"])
            )
            self.export_fresh_workbook(
                target, destination, include_headers=step["arg0"] != "0"
            )
        elif kind == "finalize":
            self.create_final_sales_report()
        else:
            raise ValueError("Jenis langkah tidak dikenal: " + str(kind))

    def execute_saved_query(self, name):
        self.database.period = self.period
        sector_sources = {
            "B_000_12_MAKE_TBLOUTLETSEKTOR_LOKAL": (
                "D_database_ql_tbloutletsektor",
                "B_TBLOUTLETSEKTOR_LOKAL",
            ),
            "B_000_12_MAKE_TBLOUTLETSEKTOR_LOKAL_OTC": (
                "D_database_otc_tbloutletsektor",
                "B_TBLOUTLETSEKTOR_LOKAL_OTC",
            ),
        }
        if name in sector_sources:
            from relational_store import identifier

            source, target = sector_sources[name]
            physical = identifier(self.database.resolve(source))
            fields = (
                "COMID",
                "KotaID",
                "SektorID",
                "OUTID",
                "NamaDivisi",
                "OutletSektorID",
            )
            # Historical masters contain duplicate outlet/sector entries. The
            # previous calculator selected the last record. Make that choice
            # explicit and stable using the newest source record ID; Sector
            # remains classification metadata and never determines the TP.
            selection = (
                "SELECT "
                + ",".join("s." + identifier(f) for f in fields)
                + " FROM "
                + physical
                + " s WHERE NOT EXISTS (SELECT 1 FROM "
                + physical
                + " newer WHERE newer.COMID=s.COMID AND newer.OUTID=s.OUTID AND (COALESCE(newer.OutletSektorID,0)>COALESCE(s.OutletSektorID,0) OR (COALESCE(newer.OutletSektorID,0)=COALESCE(s.OutletSektorID,0) AND newer.SektorID>s.SektorID)))"
            )
            return self.database.create_projection(target, selection)
        if name in ("B_008_UPDATE_MR_UNIVERSAL", "B_008_UPDATE_MR_UNIVERSAL_OTC"):
            self.apply_direct_outlet_tp(["B_SALES_LENGKAP"])
            return 0
        if name == "E_10_IS_RETURN_0":
            return 0
        query = self.database.QueryDefs(name)
        self.bind_query_parameters(query)
        if query.Type in (0, 16):
            rows = query.OpenRecordset(4)
            count = rows.RecordCount
            rows.Close()
            return count
        query.Execute(128)
        return query.RecordsAffected

    def append_division_rows_once(self, target, source, step_number):
        """The November row-count bug must never recur: exact source names only."""
        if DIVISION_TRANSFERS.get(step_number) != source:
            raise RuntimeError("Sumber transfer divisi tidak sesuai: " + str(source))
        source_fields = {f.Name.lower() for f in self.database.TableDefs(source).Fields}
        fields = [
            f.Name
            for f in self.database.TableDefs(target).Fields
            if not f.Attributes & 16 and f.Name.lower() in source_fields
        ]
        columns = ",".join(map(quote_identifier, fields))
        return self.execute_parameterized_sql(
            f"INSERT INTO [{target}] ({columns}) SELECT {columns} FROM [{source}]"
        )

    def validate_apl_transfer_counts(self):
        expected = sum(self.count_rows(t) for t in DIVISION_TRANSFERS.values())
        actual = self.count_rows("N_SALES_ALL_DIVISI")
        if expected != actual:
            raise RuntimeError(
                f"Transfer APL tidak seimbang: sumber {expected}, diterima {actual}."
            )
        if not actual:
            raise RuntimeError("Tidak ada data APL pada periode ini.")
        bad = self.read_rows(
            f"SELECT Count(*) AS n FROM N_SALES_ALL_DIVISI WHERE tahun Is Null OR bulan Is Null OR tahun<>{self.period.year} OR bulan<>{self.period.month}"
        )[0]["n"]
        if bad:
            raise RuntimeError("Data APL berisi periode yang berbeda.")
        self.database.Execute("DELETE FROM D_auto_sales_temp_matching_outlet", 128)
        self.write_workflow_log(
            "INPUT_RECONCILE", f"Sumber={expected}; diterima={actual}"
        )

    def pause_for_unmapped_products(self):
        if self.list_unmapped_products():
            raise UserInputRequired("product")
        for name in (
            "A_ZZ_02_MAKE_LOKAL_XMATCH_PRODUCT",
            "A_ZZ_02_MAKE_LOKAL_XMATCH_PRODKODEPROID",
            "A_A0_13_Trans_2APL_update_hna",
            "A_A0_13_Trans_2APL_update_hna_value",
            "A_A0_13_Trans_APL",
        ):
            self.execute_saved_query(name)
        if self.count_rows(
            "A_format_APL_before",
            "([hna] Is Null OR [hna]=0) AND IIF([VALUE_NETT] Is Null,0,[VALUE_NETT])<>0",
        ):
            raise RuntimeError("Harga master kosong/nol untuk transaksi bernilai.")

    def load_selected_month_sources(self):
        self.database.period = self.period
        self.database.reset_source_cache()
        self.report_progress(
            {
                "phase": "Membaca sumber bersama",
                "detail": "Input dan master dibaca saat dibutuhkan; tanpa salinan yang tidak dipakai.",
            }
        )
        self.database.Execute("DELETE FROM D_auto_sales_temp_matching_outlet", 128)

    def save_local_decision_patch(self, table, condition):
        """Persist the explicit decision in its single authoritative shared table."""
        keys = (
            ["comid", "outid"]
            if table == "D_sales_outlet"
            else ["comid", "disid", "kode"]
        )
        for row in self.read_rows(
            "SELECT * FROM " + quote_identifier(table) + " WHERE " + condition
        ):
            self.shared.publish_decision(table, row, keys)

    def replace_selected_sales_and_assign_ids(self):
        """Allocate exact deterministic line IDs with one ordered update per company."""
        from relational_store import identifier

        companies = [
            exact_identifier(row["comid"])
            for row in self.read_rows(
                "SELECT DISTINCT comid FROM N_TUpload_Data ORDER BY comid"
            )
        ]
        high = {
            company: int(
                self.read_rows(
                    f"SELECT MAX(slhid) AS n FROM D_sales_sales_harian WHERE comid={company}"
                )[0]["n"]
                or 0
            )
            for company in companies
        }
        with self.local_transaction():
            for name in ("WF_DeleteSelectedSales", "WF_DeleteSelectedGroups"):
                query = self.database.QueryDefs(name)
                self.bind_query_parameters(query)
                query.Execute(128)
            table = identifier(self.database.resolve("N_TUpload_Data"))
            cursor = self.shared.connection.cursor()
            for company in companies:
                count = cursor.execute(
                    "SELECT COUNT(*) FROM " + table + " WHERE comid=?", company
                ).fetchone()[0]
                exact_identifier(high[company] + int(count))
                cursor.execute("SET @pj_sales_line_no=?", high[company])
                cursor.execute(
                    "UPDATE "
                    + table
                    + " SET slhid=(@pj_sales_line_no:=@pj_sales_line_no+1) WHERE comid=? ORDER BY id",
                    company,
                )

    def list_unmatched_outlets(self):
        return self.read_rows(
            "SELECT TOP 500 * FROM D_auto_sales_temp_matching_outlet ORDER BY comid,disid,kode"
        )

    def search_outlet_candidates(self, company, search=""):
        from outlet_matching_editor import outlet_search_filter, query_rows
        from relational_store import identifier

        # Match against the same run and company that will validate the selection.
        table = identifier(self.database.resolve("D_sales_outlet"))
        match, params = outlet_search_filter(search, ("nama", "alamat_ktr"))
        cursor = self.database.connection.cursor().execute(
            f"""SELECT comid,outid,nama,alamat_ktr,kodepos,kabupaten
                FROM {table} WHERE comid=? AND {match}
                ORDER BY nama,outid LIMIT 200""",
            exact_identifier(company), *params,
        )
        return query_rows(cursor)

    @require_exclusive_decision
    def save_user_selected_outlet_match(self, company, distributor, code, outlet):
        company, distributor, outlet = map(
            exact_identifier, (company, distributor, outlet)
        )
        condition = f"comid={company} AND disid={distributor} AND kode=" + sql_text(
            code
        )
        self.assert_isolated_mysql_workspace()
        queue = self.read_rows(
            "SELECT * FROM D_auto_sales_temp_matching_outlet WHERE " + condition
        )
        if not queue:
            raise ValueError("Pilih baris antrean yang masih tersedia.")
        if (
            self.count_rows("D_sales_outlet", f"comid={company} AND outid={outlet}")
            != 1
        ):
            raise ValueError("Outlet pilihan tidak tersedia di perusahaan ini.")
        q = queue[0]
        with self.local_transaction():
            self.database.Execute(
                "DELETE FROM D_sales_matching_outlet WHERE " + condition, 128
            )
            self.insert_local_record(
                "D_sales_matching_outlet",
                {
                    "comid": company,
                    "disid": distributor,
                    "kode": code,
                    "id": outlet,
                    "nama": q["nama"],
                    "keterangan": q["keterangan"],
                    "kodepos": q["kode_pos"],
                },
            )
            self.save_local_decision_patch("D_sales_matching_outlet", condition)
            self.database.Execute(
                "DELETE FROM D_auto_sales_temp_matching_outlet WHERE " + condition, 128
            )
        self.write_workflow_log("MATCH", condition + " -> " + str(outlet))

    def insert_local_record(self, table, values):
        """Insert one validated typed work record using bound MySQL values."""
        from relational_store import identifier

        fields = {
            field.Name.casefold(): field.specification
            for field in self.database.TableDefs(table).Fields
        }
        clean = {}
        for name, value in values.items():
            if name.casefold() not in fields:
                raise ValueError("Unknown work field: " + name)
            field = fields[name.casefold()]
            if isinstance(value, dt.datetime):
                value = value.replace(tzinfo=None)
            elif isinstance(value, dt.date):
                value = dt.datetime.combine(value, dt.time())
            if value is not None and field["type"] == 20:
                text = format(value, ".15g") if isinstance(value, float) else str(value)
                value = DECIMAL(text).quantize(
                    DECIMAL(10) ** -int(field.get("scale", 8)),
                    rounding=decimal.ROUND_DOWN,
                )
            elif field["type"] in (10, 12) and isinstance(value, (int, float, DECIMAL)):
                value = format(DECIMAL(str(value)).normalize(), "f")
            clean[name] = value
        self.shared.connection.cursor().execute(
            "INSERT INTO "
            + identifier(self.database.resolve(table))
            + " ("
            + ",".join(map(identifier, clean))
            + ") VALUES ("
            + ",".join("?" for _ in clean)
            + ")",
            *clean.values(),
        )

    @require_exclusive_decision
    def create_local_outlet_for_selected_queue_row(self, company, distributor, code):
        company, distributor = map(exact_identifier, (company, distributor))
        condition = f"comid={company} AND disid={distributor} AND kode=" + sql_text(
            code
        )
        queue = self.read_rows(
            "SELECT * FROM D_auto_sales_temp_matching_outlet WHERE " + condition
        )
        if not queue:
            raise ValueError("Antrean sudah diproses.")
        q = queue[0]
        name = str(q["nama"] or "").strip()
        address = str(q["keterangan"] or "")
        postcode = str(q["kode_pos"] or "")
        city = str(q["kota"] or "")
        from customer_details import details_for_new_outlet

        customer_details = details_for_new_outlet(self, company, distributor, code)
        name = customer_details.get("nama") or name
        address = customer_details.get("alamat_ktr") or address
        postcode = customer_details.get("kodepos") or postcode
        city = customer_details.get("kabupaten") or city
        if (
            not name
            or max(len(name), len(address), len(city)) > 250
            or len(postcode) > 20
        ):
            raise ValueError(
                "Nama wajib diisi; nama/alamat/kota maksimal 250, kode pos maksimal 20 karakter."
            )
        companies = self.read_rows(
            f"SELECT nama_comid FROM D_sales_communication_points WHERE comid={company}"
        )
        if len(companies) != 1:
            raise ValueError("Perusahaan tidak tersedia atau ganda.")
        with self.local_transaction():
            outlet = exact_identifier(
                int(
                    self.read_rows(
                        f"SELECT Max(outid) AS n FROM D_sales_outlet WHERE comid={company}"
                    )[0]["n"]
                    or 0
                )
                + 1
            )
            if self.shared:
                # The run may have paused while another PC created an outlet.
                # Allocate from the shared high-water mark under the same lease.
                maximum = (
                    self.shared.connection.cursor()
                    .execute(
                        "SELECT MAX(outid) FROM pj_d_sales_outlet WHERE comid=?",
                        company,
                    )
                    .fetchone()[0]
                )
                outlet = exact_identifier(int(maximum or 0) + 1)
            self.insert_local_record(
                "D_sales_outlet",
                {
                    "comid": company,
                    "outid": outlet,
                    "nama": name,
                    "alamat_ktr": address,
                    "kodepos": postcode,
                    "kabupaten": city,
                    "kecamatan": customer_details.get("kecamatan"),
                    "kelurahan": customer_details.get("kelurahan"),
                    "kategori": 1,
                    "kota_ktr": companies[0]["nama_comid"],
                },
            )
            self.save_local_decision_patch(
                "D_sales_outlet", f"comid={company} AND outid={outlet}"
            )
            # Reuse the matching write logic without a nested workspace transaction.
            self.database.Execute(
                "DELETE FROM D_sales_matching_outlet WHERE " + condition, 128
            )
            self.insert_local_record(
                "D_sales_matching_outlet",
                {
                    "comid": company,
                    "disid": distributor,
                    "kode": code,
                    "id": outlet,
                    "nama": name,
                    "keterangan": address,
                    "kodepos": postcode,
                },
            )
            self.save_local_decision_patch("D_sales_matching_outlet", condition)
            self.database.Execute(
                "DELETE FROM D_auto_sales_temp_matching_outlet WHERE " + condition, 128
            )
        self.write_workflow_log("NEW_OUTLET", condition + " -> " + str(outlet))
        return str(outlet)

    def list_unmapped_products(self):
        return self.read_rows(
            "SELECT x.KODE_COMP,x.comid,x.disid,x.KODEPROD,First(a.NAMA_PRD) AS nama FROM (A_xSL_Hr_APL_MtchDist AS x LEFT JOIN D_new_autosales_xmatch_product AS m ON x.comid=m.comid AND x.disid=m.disid AND x.KODEPROD=m.kode) LEFT JOIN A_xSL_APL AS a ON x.KODE_COMP=a.KODE_COMP AND x.KODEPROD=a.KODE_PRD WHERE m.id Is Null GROUP BY x.KODE_COMP,x.comid,x.disid,x.KODEPROD"
        )

    def search_product_candidates(self, search=""):
        return self.read_rows(
            "PARAMETERS pSearch Text(255); SELECT TOP 200 proid,nama FROM D_sales_product WHERE nama Like pSearch ORDER BY nama",
            {"pSearch": "*" + str(search)[:200] + "*"},
        )

    @require_exclusive_decision
    def save_user_selected_product_match(
        self, company, distributor, code, name, product
    ):
        company, distributor, product = map(
            exact_identifier, (company, distributor, product)
        )
        condition = f"comid={company} AND disid={distributor} AND kode=" + sql_text(
            code
        )
        if (
            product <= 0
            or self.count_rows("D_sales_product", "proid=" + str(product)) != 1
        ):
            raise ValueError("Produk pilihan tidak tersedia.")
        with self.local_transaction():
            self.database.Execute(
                "DELETE FROM D_new_autosales_xmatch_product WHERE " + condition, 128
            )
            self.insert_local_record(
                "D_new_autosales_xmatch_product",
                {
                    "comid": company,
                    "disid": distributor,
                    "kode": str(code),
                    "nama": str(name),
                    "id": product,
                    "user": os.environ.get("COMPUTERNAME", "Python"),
                },
            )
            self.save_local_decision_patch("D_new_autosales_xmatch_product", condition)

    def prepare_complete_gp_report(self):
        """Prepare the complete ERP input, and pause for explicit tender choices.

        The old GP snapshot excluded the NONREGULER rows which were appended to
        BEF_GP_Ecatnull later in macro 2. That complete table is ready by macro 5.
        Rebuilding here is idempotent when a paused run is resumed.
        """
        source = "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull"
        target = "C_REPORT_HARIAN_QL_GP"
        columns = ",".join(
            quote_identifier(f.Name) for f in self.database.TableDefs(target).Fields
        )
        with self.local_transaction():
            self.database.Execute("DELETE FROM [" + target + "]", 128)
            self.database.Execute(
                "INSERT INTO ["
                + target
                + "] ("
                + columns
                + ") SELECT "
                + columns
                + " FROM ["
                + source
                + "]",
                128,
            )
            for name in (
                "C_Update_Item_Code",
                "C_Update_ID_ERP",
                "C_Update_Sales_Person",
            ):
                self.execute_saved_query(name)
            self.database.Execute(
                "UPDATE [C_REPORT_HARIAN_QL_GP] SET [Sales Person]='BLANK_QL2' WHERE [Sales Person] Is Null OR Trim([Sales Person])=''",
                128,
            )
            self.database.Execute(
                "UPDATE [C_REPORT_HARIAN_QL_GP] SET [Sales Person]=Trim([Sales Person]) & '_QL2' WHERE Right(Trim([Sales Person]),4)<>'_QL2'",
                128,
            )
            people = self.database.OpenRecordset(
                "SELECT [Sales Person] FROM C_REPORT_HARIAN_QL_GP", 2
            )
            try:
                while not people.EOF:
                    old = people.Fields(0).Value
                    new = normalize_sales_person_name(old)
                    if old != new:
                        people.Edit()
                        people.Fields(0).Value = new
                        people.Update()
                    people.MoveNext()
            finally:
                people.Close()
            self.database.Execute(
                "UPDATE [C_REPORT_HARIAN_QL_GP] SET tanggal_faktur=DateValue(tanggal_faktur)",
                128,
            )
        if self.shared:
            if self.list_pending_tender_reviews():
                raise UserInputRequired("tender")
            self.apply_confirmed_tender_classifications()

    def list_pending_tender_reviews(self):
        """Group positive sold quantities by invoice/product; strictly >10,000."""
        if not self.shared:
            return []
        decisions = self.shared.tender_decisions()
        rows = self.read_rows(
            "SELECT comid,disid,nomor_faktur,proid,First(C_REPORT_HARIAN_QL_GP.product) AS product,Sum(quantity) AS sold_quantity FROM C_REPORT_HARIAN_QL_GP WHERE quantity>0 GROUP BY comid,disid,nomor_faktur,proid HAVING Sum(quantity)>10000"
        )
        pending = [row for row in rows if self.shared.tender_key(row) not in decisions]
        for row in pending:
            codes = self.read_rows(
                "SELECT DISTINCT a.KODE_PROD FROM (A_APL AS a INNER JOIN D_new_autosales_xmatch_dist AS d ON a.KODE_COMP=d.KODE) INNER JOIN D_new_autosales_xmatch_product AS p ON (d.COMID=p.comid) AND (d.DISID=p.disid) AND (a.KODE_PROD=p.kode) WHERE d.COMID=[pCompany] AND d.DISID=[pDistributor] AND a.NO_FAKTUR=[pInvoice] AND p.id=[pProduct]",
                {
                    "pCompany": row["comid"],
                    "pDistributor": row["disid"],
                    "pInvoice": row["nomor_faktur"],
                    "pProduct": row["proid"],
                },
            )
            row["KODE_PROD_LIST"] = sorted({str(r["KODE_PROD"]) for r in codes})
            if not row["KODE_PROD_LIST"]:
                raise RuntimeError(
                    "Kode produk distributor tidak ditemukan untuk faktur "
                    + str(row["nomor_faktur"])
                )
            row["KODE_PROD"] = ",".join(row["KODE_PROD_LIST"])
        return pending

    @require_exclusive_decision
    def save_user_tender_decision(
        self, company, distributor, invoice, product, is_tender
    ):
        if not isinstance(is_tender, bool):
            raise ValueError("Pilih Ya atau Tidak untuk TENDER.")
        key = tuple(
            str(v)
            for v in (
                exact_identifier(company),
                exact_identifier(distributor),
                str(invoice),
                exact_identifier(product),
            )
        )
        row = next(
            (
                r
                for r in self.list_pending_tender_reviews()
                if self.shared.tender_key(r) == key
            ),
            None,
        )
        if row is None:
            raise ValueError("Baris tender sudah ditinjau atau tidak tersedia.")
        self.shared.save_tender_decision(row, is_tender)
        self.write_workflow_log(
            "TENDER_DECISION",
            str(invoice) + " / " + str(product) + ": " + str(is_tender),
        )

    def apply_confirmed_tender_classifications(self):
        """A confirmed tender takes precedence over REGULER/NONREGULER."""
        confirmed = [
            key for key, value in self.shared.tender_decisions().items() if value
        ]
        for table in (
            "B_REPORT_HARIAN",
            "C_REPORT_HARIAN_QL",
            "C_REPORT_HARIAN_QL_GP",
            "C_REPORT_HARIAN_QL_BEF_ECATNULL",
            "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull",
        ):
            for company, distributor, invoice, product in confirmed:
                self.execute_parameterized_sql(
                    "UPDATE ["
                    + table
                    + "] SET reguler_non_reguler='TENDER' WHERE comid=[pCompany] AND disid=[pDistributor] AND nomor_faktur=[pInvoice] AND proid=[pProduct]",
                    {
                        "pCompany": company,
                        "pDistributor": distributor,
                        "pInvoice": invoice,
                        "pProduct": product,
                    },
                )

    def resolve_export_path(self, original):
        path = str(original).replace("\\\\", "\\")
        leaf = pathlib.PureWindowsPath(path).name
        if leaf.lower() in (
            "report_harian_outlet_gpasli.xlsx",
            "report_harian_gp.xlsx",
        ):
            return self.period.output_folder / leaf
        pieces = [
            p
            for p in pathlib.PureWindowsPath(path).parts
            if p not in ("\\", "/") and ":" not in p and p not in (".", "..")
        ]
        return self.period.output_folder / "details" / pathlib.Path(*pieces)

    def import_generated_workbook(self, target, filename):
        """Pass typed report rows downstream without an Excel write/read cycle.

        User-facing workbooks retain their original import layout. Internally the
        next stage consumes the same selected columns directly from MySQL.
        """
        from relational_store import identifier

        source = (
            "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull"
            if target == "U_REPORT_HARIAN_QL"
            else "C_REPORT_HARIAN_QL_GP"
        )
        fields = [field.Name for field in self.database.TableDefs(source).Fields]
        if target == "U_REPORT_HARIAN_QL":
            fields = fields[:70] + fields[81:]
        available = {
            field.Name.casefold(): field.Name
            for field in self.database.TableDefs(target).Fields
        }
        if not all(field.casefold() in available for field in fields):
            raise RuntimeError("Skema input laporan berikutnya tidak cocok: " + target)
        destination = [available[field.casefold()] for field in fields]
        selection = (
            "SELECT "
            + ",".join(map(identifier, fields))
            + " FROM "
            + identifier(self.database.resolve(source))
        )
        selection = self.database.coerce_selection(target, destination, selection)
        with self.local_transaction():
            cursor = self.shared.connection.cursor()
            table = identifier(self.database.resolve(target))
            cursor.execute("DELETE FROM " + table)
            cursor.execute(
                "INSERT INTO "
                + table
                + " ("
                + ",".join(map(identifier, destination))
                + ") "
                + selection
            )

    def export_fresh_workbook(self, source, destination, include_headers=True):
        """Create a new XLSX, never append worksheets to yesterday's workbook.

        Legacy XLS exports are now XLSX: Python writes OOXML directly, retaining
        headings and row values without depending on Excel or VBA automation.
        """
        destination = pathlib.Path(destination).with_suffix(".xlsx")
        destination.parent.mkdir(parents=True, exist_ok=True)
        erp_invoice = source == "E_Report_ERP"
        # Keterangan is an internal workflow marker, absent from the ERP import.
        columns = (
            ",".join(
                quote_identifier(f.Name)
                for f in self.database.TableDefs(source).Fields
                if f.Name != "Keterangan"
            )
            if erp_invoice
            else "*"
        )
        query = self.database.CreateQueryDef(
            "", "SELECT " + columns + " FROM " + quote_identifier(source)
        )
        self.bind_query_parameters(query)
        rows = query.OpenRecordset(4)
        # Legacy upload readers require an explicit used range and traditional
        # Excel date serials. Keep ISO date-only cells for the GP/ERP workflow.
        legacy_upload = source.startswith("U_REPORT_") or erp_invoice
        if erp_invoice:
            include_headers = True
        workbook = Workbook(write_only=not legacy_upload)
        workbook.iso_dates = not legacy_upload
        if legacy_upload:
            sheet = workbook.active
            sheet.title = (
                "Report_ERP" if erp_invoice else source.removeprefix("U_")[:31]
            )
        else:
            sheet = workbook.create_sheet("Data")
        count = 0
        field_names = [f.Name for f in rows.Fields]
        if include_headers:
            sheet.append(field_names)
        try:
            for row in iter_deterministic_report_rows(
                rows, field_names, destination.parent
            ):
                values = []
                for name, value in zip(field_names, row):
                    if erp_invoice and isinstance(value, str):
                        # Personnel lookups may contain trailing padding; the
                        # import template requires clean, otherwise exact text.
                        value = value.strip()
                    if isinstance(value, dt.datetime):
                        value = (
                            value.date()
                            if name.lower()
                            in ("tanggal_faktur", "customer's purchase order date")
                            else value.replace(tzinfo=None)
                        )
                    if isinstance(value, dt.date) and not isinstance(
                        value, dt.datetime
                    ):
                        cell = WriteOnlyCell(sheet, value)
                        cell.number_format = "mm-dd-yy" if erp_invoice else "yyyy-mm-dd"
                        value = cell
                    values.append(value)
                sheet.append(values)
                count += 1
            temp = destination.with_name("~export_" + uuid.uuid4().hex + ".xlsx")
            workbook.save(temp)
            if legacy_upload:
                normalize_legacy_xlsx_relationships(temp)
        except BaseException:
            try:
                sheet.close()
            except Exception:
                pass
            workbook.close()
            raise
        finally:
            rows.Close()
            query.Close()
        self.publish_generated_file(temp, destination)
        self.write_workflow_log("EXPORT", f"{source}: {count} rows -> {destination}")
        return destination

    def publish_generated_file(self, temporary, destination):
        """Preserve an existing report, then atomically publish the new file."""
        backup = None
        if destination.exists():
            folder = destination.parent / "Backups"
            folder.mkdir(exist_ok=True)
            backup = folder / (
                destination.stem
                + "_"
                + dt.datetime.now().strftime("%Y%m%d_%H%M%S")
                + "_"
                + uuid.uuid4().hex[:8]
                + destination.suffix
            )
            shutil.copy2(destination, backup)
        try:
            os.replace(temporary, destination)
        except PermissionError:
            raise RuntimeError(
                "Tutup file Excel tujuan, lalu lanjutkan: " + str(destination)
            )

    def create_final_sales_report(self):
        """Rebuild current GPASLI data, delete BS:CC exactly once, and publish."""
        self.validate_sales_transactions_against_apl()
        sources = self.read_rows(
            "SELECT target FROM WFSteps WHERE kind='export' AND arg1 Like '*REPORT_HARIAN_OUTLET_GPASLI.XLSX'"
        )
        if len(sources) != 1:
            raise RuntimeError("Sumber ekspor akhir tidak dapat diidentifikasi.")
        raw = self.export_fresh_workbook(
            sources[0]["target"],
            self.resolve_export_path("REPORT_HARIAN_OUTLET_GPASLI.xlsx"),
        )
        book = load_workbook(raw)
        if len(book.worksheets) != 1:
            raise RuntimeError("Laporan harus mempunyai satu worksheet.")
        sheet = book.worksheets[0]
        sheet.title = "REPORT_HARIAN_QL"
        sheet.delete_cols(71, 11)  # BS=71, CC=81: inclusive removal is exactly 11.
        destination = self.period.output_folder / "REPORT_HARIAN_QL.xlsx"
        temporary = destination.with_name("~final_" + uuid.uuid4().hex + ".xlsx")
        book.save(temporary)
        book.close()
        self.publish_generated_file(temporary, destination)
        self.write_workflow_log(
            "FINAL", f"{destination}; one worksheet; original columns BS:CC removed"
        )
        return destination

    def dashboard_summary(self):
        state = self.get_processing_state()
        tables = {t.Name for t in self.database.TableDefs}
        counts = {
            name: (self.count_rows(table) if table in tables else None)
            for name, table in [
                ("apl", "A_APL"),
                ("sales", "D_sales_sales_harian"),
                ("report", "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull"),
                ("unmatched_outlets", "D_auto_sales_temp_matching_outlet"),
            ]
        }
        return {
            "state": state,
            "counts": counts,
            "database": str(self.path),
            "python": __import__("sys").version.split()[0],
            "total_steps": self.count_rows("WFSteps"),
        }

    def validate_sales_transactions_against_apl(self):
        """Compare exact transaction multisets without discarding duplicate lines.

        Identical legitimate APL lines (for example two batches on one invoice)
        retain their original multiplicity. Prices/discounts are canonical Decimal
        strings at the local cache's eight-decimal precision; IDs never pass
        through a NumPy float array. Extra records are accepted only when their
        explicit realokasi=1 flag is protected by the original business rule.
        """

        raw = []
        for table in DIVISION_TRANSFERS.values():
            raw += self.read_rows(
                "SELECT COMID,DISID,NO_FAKTUR,CDate(TANGGAL) AS transaction_date,PROID,KODE_LANG,QUANTUM,hna,VALUE2,VALUE_ASLI,DISKON,DISC_P,DISC_BERNO,DISC_DISTRIBUTOR FROM ["
                + table
                + "]"
            )
        sales = self.read_rows(
            "SELECT comid,disid,nomor_faktur,tanggal_faktur,proid,kode_outlet,quantity,hna,value_net,value_asli,diskon,disc_p,disc_berno,disc_distributor,realokasi FROM D_sales_sales_harian"
        )

        def canonical_number(value):
            return (
                "<NULL>"
                if value is None
                else str(
                    DECIMAL(str(value)).quantize(DECIMAL("0.00000001")).normalize()
                )
            )

        def transaction_key(row, is_raw):
            r = {k.lower(): v for k, v in row.items()}
            values = [
                canonical_number(r["comid"]),
                canonical_number(r["disid"]),
                str(r["no_faktur" if is_raw else "nomor_faktur"]).strip(),
                r["transaction_date" if is_raw else "tanggal_faktur"]
                .date()
                .isoformat(),
                canonical_number(r["proid"]),
                str(r["kode_lang" if is_raw else "kode_outlet"]).strip(),
                canonical_number(r["quantum" if is_raw else "quantity"]),
            ]
            values += [
                canonical_number(r[a if is_raw else b])
                for a, b in [
                    ("hna", "hna"),
                    ("value2", "value_net"),
                    ("value_asli", "value_asli"),
                    ("diskon", "diskon"),
                    ("disc_p", "disc_p"),
                    ("disc_berno", "disc_berno"),
                    ("disc_distributor", "disc_distributor"),
                ]
            ]
            return tuple(values)

        columns = [
            "company",
            "distributor",
            "invoice",
            "date",
            "product",
            "outlet_code",
            "quantity",
            "price",
            "net",
            "gross",
            "discount",
            "disc_p",
            "disc_berno",
            "disc_distributor",
        ]

        def counts(rows, is_raw):
            return collections.Counter(transaction_key(row, is_raw) for row in rows)

        incoming, actual = counts(raw, True), counts(sales, False)
        missing = sum((incoming - actual).values())
        extra = actual - incoming
        protected = counts([r for r in sales if r["realokasi"] == 1], False)
        allowed = sum(min(value, protected.get(key, 0)) for key, value in extra.items())
        surplus = sum(extra.values()) - allowed
        if missing or surplus:
            raise RuntimeError(
                f"Rekonsiliasi transaksi gagal: {missing} baris kurang, {surplus} salinan tambahan. Laporan tidak diterbitkan."
            )
        result = {
            "input_rows": len(raw),
            "sales_rows": len(sales),
            "preserved_reallocation_rows": allowed,
            "transaction_and_financial_values": "MATCH",
        }
        self.write_workflow_log("FINANCIAL_RECONCILE", json.dumps(result))
        return result

    def run_until_manual_input_or_completion(self, period=None):
        """Create isolated work data for a fresh run; resume only its own checkpoint."""
        chosen = period or self.period
        chosen.validate()
        with self.exclusive_processing_lease():
            state = self.get_processing_state()
            chosen = period or self.period
            changed = (chosen.year, chosen.month) != (
                int(state["run_year"]),
                int(state["run_month"]),
            )
            if (
                changed
                and state["status"].startswith("WAITING_")
                and not getattr(self, "force_new_run", False)
            ):
                raise ValueError(
                    "Selesaikan pilihan untuk periode tersimpan, atau mulai ulang proses dengan --restart."
                )
            self.shared.require_apl_source_for_period(chosen)
            fingerprint = self.distributor_source_fingerprint(chosen)
            cursor = self.shared.connection.cursor()
            recorded = cursor.execute(
                "SELECT source_sha256 FROM pj_process_runs WHERE namespace=?",
                self.database.namespace,
            ).fetchone()[0]
            changed_source = recorded is not None and recorded != fingerprint
            if (
                getattr(self, "force_new_run", False)
                or state["status"] == "COMPLETE"
                or changed_source
                or (state["status"] == "FAILED" and changed)
            ):
                self.shared.require_apl_source_for_period(chosen)
                self.report_progress(
                    {
                        "status": "RUNNING",
                        "step": 1,
                        "phase": "Menyiapkan proses terpisah",
                        "detail": "Membuat ruang kerja MySQL untuk run baru.",
                    }
                )
                self.database.create_workspace(chosen.year, chosen.month)
                self.period = chosen
                self.database.period = chosen
                self._active_structure_signature = None
            cursor.execute(
                "UPDATE pj_process_runs SET source_sha256=?,status='RUNNING',tahun=?,bulan=? WHERE namespace=?",
                fingerprint,
                chosen.year,
                chosen.month,
                self.database.namespace,
            )
            try:
                return self._run_ordered_workflow(chosen)
            finally:
                try:
                    current = self.get_processing_state()
                    cursor.execute(
                        "UPDATE pj_process_runs SET status=? WHERE namespace=?",
                        current["status"],
                        self.database.namespace,
                    )
                except Exception:
                    pass

    def distributor_source_fingerprint(self, period):
        """Detect a changed CSV before resuming a saved intermediate stage."""
        import hashlib

        start = dt.datetime(period.year, period.month, 1)
        end = (start + dt.timedelta(days=32)).replace(day=1)
        columns = self.shared.manifest["A_APL"]["columns"]
        cursor = self.shared.connection.cursor().execute(
            "SELECT "
            + ",".join("`" + c + "`" for c in columns)
            + " FROM "
            + self.shared.guarded_table("A_APL")
            + " WHERE TANGGAL>=? AND TANGGAL<?",
            start,
            end,
        )
        hashes = [
            hashlib.sha256(
                json.dumps(list(row), default=str, ensure_ascii=False).encode()
            ).digest()
            for row in cursor.fetchall()
        ]
        return hashlib.sha256(b"".join(sorted(hashes))).hexdigest()

    @contextlib.contextmanager
    def atomic_processing_step(self, step):
        """Commit non-idempotent row changes together with their checkpoint.

        Make-table rules are safe to rebuild after interruption. Append/update
        rules must not be repeated if a connection disappears after COMMIT.
        """
        kind = step["kind"]
        transactional = kind in (
            "append_table",
            "assign_sales_ids",
            "clear_sales_period",
            "validate_month",
        )
        if kind == "query":
            query = self.database.queries[step["target"].casefold()]
            transactional = (
                query["type"] in (32, 48, 64)
                and step["target"] != "E_0009_Append_Data_Customer"
            )
        if transactional:
            # MySQL DDL commits implicitly. Materialize inputs BEFORE opening
            # the checkpoint transaction, so lazy caches cannot split a step.
            self.database.resolve("WFState")
            if kind == "query":
                self.database.compiler.compile(
                    query["sql"],
                    {"pYear": self.period.year, "pMonth": self.period.month},
                )
                if step["target"].startswith("B_008_UPDATE_MR_UNIVERSAL"):
                    for source in ("D_database_ql_tblstruktur", "C_Sales_Person"):
                        self.database.resolve(source)
                    self.ensure_direct_outlet_tp_table()
            elif kind == "append_table":
                self.database.resolve(step["target"])
                self.database.resolve(step["arg0"])
            elif kind == "assign_sales_ids":
                for source in (
                    "N_TUpload_Data",
                    "D_sales_sales_harian",
                    "D_sales_sales_harian_group",
                ):
                    if source in self.database.schemas:
                        self.database.resolve(source)
                for name in ("WF_DeleteSelectedSales", "WF_DeleteSelectedGroups"):
                    self.database.compiler.compile(
                        self.database.queries[name.casefold()]["sql"],
                        {"pYear": self.period.year, "pMonth": self.period.month},
                    )
            elif kind == "clear_sales_period":
                for source in ("D_otcsql_dbo_tblsales_se", "D_dbase_gtr_tblsales_gtr"):
                    self.database.resolve(source)
            try:
                with self.local_transaction():
                    yield
            except BaseException:
                self._state_namespace = None
                raise
        else:
            yield
