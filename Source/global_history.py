"""Read-only cross-PC history, with filtering before global pagination.

Each source is a fixed SQL definition. Browser input can supply values only,
never table or column names. Large before/after records load on demand.
"""

import datetime as dt
from dataclasses import dataclass

from outlet_matching_editor import query_rows, search_pattern


@dataclass(frozen=True)
class HistorySource:
    label: str
    table: str
    key: str
    timestamp: str
    event: str
    reference: str
    summary: str
    pc: str = "''"
    user: str = "''"
    severity: str = "'info'"
    run: str = "''"
    searchable: tuple = ()
    latest_only: bool = False


# Decisions without an append-only journal are explicitly labelled latest-only.
# Their timestamps do not establish a history of earlier versions.
SOURCES = {
    "master": HistorySource(
        "Master produk dan cabang", "pj_master_history", "history_id", "created",
        "event_type", "CONCAT(entity,' / ',reference_code)", "reason",
        "source_pc", "source_user",
        searchable=("entity", "reference_code", "before_json", "after_json", "reason"),
    ),
    "workflow": HistorySource(
        "Proses sales",
        "pj_wflog",
        "_pj_row",
        "COALESCE(logged_at,created)",
        "status",
        "CONCAT(COALESCE(run_id,''),' · Langkah ',COALESCE(step_no,0))",
        "COALESCE(detail,'')",
        "COALESCE(_pj_pc,'')",
        severity="CASE WHEN status LIKE '%FAIL%' OR status='ERROR' THEN 'error' ELSE 'info' END",
        run="COALESCE(run_id,'')",
        searchable=("detail", "run_id", "status", "_pj_pc"),
    ),
    "outlet_tp": HistorySource(
        "Assignment outlet → TP",
        "pj_outlet_tp_history",
        "history_id",
        "created",
        "'Ubah TP outlet'",
        "CONCAT(comid,'/',outid,' · ',division)",
        "CONCAT(COALESCE(CAST(old_tpid AS CHAR),'Belum ada'),' → ',new_tpid,' · ',reason)",
        "source_pc",
        "source_user",
        searchable=("reason", "before_json", "after_json", "source_pc", "source_user"),
    ),
    "salesperson": HistorySource(
        "Nama & struktur salesperson",
        "pj_salesperson_history",
        "history_id",
        "created",
        "event_type",
        "CONCAT(COALESCE(tahun,''),'/',COALESCE(bulan,''),' · ',COALESCE(role,''),' ',COALESCE(person_id,''))",
        "reason",
        "source_pc",
        "source_user",
        searchable=(
            "reason",
            "before_json",
            "after_json",
            "source_pc",
            "source_user",
            "event_type",
        ),
    ),
    "outlet_matching": HistorySource(
        "Koreksi outlet matching",
        "pj_outlet_matching_audit",
        "audit_id",
        "created",
        "'Koreksi matching outlet'",
        "CONCAT(comid,'/',disid,' · ',distributor_code)",
        "CONCAT(COALESCE(old_outid,0),' → ',new_outid,' · ',reason)",
        "source_pc",
        searchable=(
            "reason",
            "distributor_code",
            "before_json",
            "after_json",
            "source_pc",
        ),
    ),
    "sales_import": HistorySource(
        "Upload CSV sales",
        "pj_source_imports",
        "id",
        "created",
        "'Upload CSV sales'",
        "relative_filename",
        "CONCAT(row_count,' baris diimpor')",
        searchable=("relative_filename", "source_sha256"),
    ),
    "customer_import": HistorySource(
        "Upload Customer Details",
        "pj_customer_detail_imports",
        "import_id",
        "created",
        "'Upload Customer Details'",
        "filename",
        "CONCAT('Impor ',import_id)",
        "source_pc",
        "source_user",
        searchable=("filename", "summary_json", "source_pc", "source_user"),
    ),
    "customer_changes": HistorySource(
        "Perubahan informasi outlet",
        "pj_customer_detail_history",
        "history_id",
        "created",
        "'Perbarui informasi outlet'",
        "CONCAT(comid,'/',outid)",
        "CONCAT('Impor ',import_id)",
        searchable=("before_json", "after_json", "import_id"),
    ),
    "tp_blank": HistorySource(
        "Outlet Blanks · keputusan terakhir",
        "pj_tp_assignments",
        "assignment_key",
        "modified",
        "'TP Outlet Blanks (terakhir)'",
        "CONCAT('TP ',tpid)",
        "identity_json",
        searchable=("identity_json", "CAST(tpid AS CHAR)"),
        latest_only=True,
    ),
    "panel": HistorySource(
        "Panel · keputusan terakhir",
        "pj_sales_panel",
        "line_key",
        "modified",
        "'Alokasi Panel (terakhir)'",
        "line_key",
        "'Keputusan alokasi produk tersimpan'",
        searchable=("line_key", "decision_json"),
        latest_only=True,
    ),
    "tender": HistorySource(
        "TENDER · keputusan terakhir",
        "pj_sls_tender",
        "CONCAT(comid,'/',disid,'/',nomor_faktur,'/',proid)",
        "modified",
        "'TENDER (terakhir)'",
        "nomor_faktur",
        "CONCAT('Produk ',proid,' · KODE_PROD ',COALESCE(KODE_PROD,''))",
        searchable=("nomor_faktur", "KODE_PROD", "CAST(proid AS CHAR)"),
        latest_only=True,
    ),
}


def parse_date(value):
    try:
        return dt.date.fromisoformat(str(value)) if value else None
    except ValueError:
        raise ValueError("Tanggal filter tidak valid. Gunakan YYYY-MM-DD.") from None


def history_text(expression):
    """Give every history text column the same explicit MySQL collation.

    Legacy journals use different character sets/collations. UNION must agree
    column by column, regardless of the driver's connection collation. Convert
    at the read boundary; the underlying audit records remain untouched.
    """
    return "CONVERT((" + expression + ") USING utf8mb4) COLLATE utf8mb4_unicode_ci"


class GlobalHistory:
    def __init__(self, store):
        self.store = store
        tables = {
            r[0]
            for r in store.connection.cursor()
            .execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()"
            )
            .fetchall()
        }
        self.sources = {
            key: spec for key, spec in SOURCES.items() if spec.table in tables
        }

    def list_entries(
        self,
        source="",
        search="",
        date_from=None,
        date_to=None,
        errors_only=False,
        page=1,
        as_of=None,
    ):
        if source and source not in self.sources:
            raise ValueError("Jenis riwayat tidak tersedia.")
        start, end = parse_date(date_from), parse_date(date_to)
        if start and end and start > end:
            raise ValueError(
                "Tanggal awal harus sebelum atau sama dengan tanggal akhir."
            )
        cursor = self.store.connection.cursor()
        try:
            snapshot = (
                dt.datetime.fromisoformat(str(as_of))
                if as_of
                else cursor.execute("SELECT CURRENT_TIMESTAMP(6)").fetchone()[0]
            )
            if snapshot.tzinfo is not None:
                raise ValueError()
        except ValueError:
            raise ValueError("Waktu snapshot riwayat tidak valid.") from None
        selected = {source: self.sources[source]} if source else self.sources
        selects, counts, args = [], [], []
        for key, spec in selected.items():
            conditions, params = [spec.timestamp + "<=?"], [snapshot]
            if start:
                conditions.append(spec.timestamp + ">=?")
                params.append(dt.datetime.combine(start, dt.time()))
            if end:
                conditions.append(spec.timestamp + "<?")
                params.append(
                    dt.datetime.combine(end + dt.timedelta(days=1), dt.time())
                )
            if errors_only:
                conditions.append(history_text(spec.severity) + "='error'")
            if str(search or "").strip():
                expressions = (
                    spec.reference,
                    spec.summary,
                    spec.event,
                    spec.pc,
                    spec.user,
                    *spec.searchable,
                )
                conditions.append(
                    "CONCAT_WS(' ',"
                    + ",".join(history_text(e) for e in expressions)
                    + ") LIKE ? ESCAPE '!'"
                )
                params.append(search_pattern(search))
            where = " FROM `" + spec.table + "` WHERE " + " AND ".join(conditions)
            # Dates retain their native type. Normalize ALL text projections,
            # including IDs, literals and empty fallbacks in each UNION branch.
            text_fields = {
                "source": f"'{key}'",
                "event_id": f"CAST({spec.key} AS CHAR)",
                "event": spec.event,
                "reference": spec.reference,
                "summary": "LEFT(" + spec.summary + ",600)",
                "source_pc": spec.pc,
                "source_user": spec.user,
                "severity": spec.severity,
                "run_id": spec.run,
            }
            fields = [
                history_text(expression) + " AS `" + name + "`"
                for name, expression in text_fields.items()
            ]
            fields.insert(2, spec.timestamp + " AS occurred_at")
            selects.append("SELECT " + ",".join(fields) + where)
            counts.append("SELECT COUNT(*) AS n" + where)
            args.extend(params)
        if not selects:
            total, rows, page, pages = 0, [], 1, 1
        else:
            total = int(
                cursor.execute(
                    "SELECT SUM(n) FROM (" + " UNION ALL ".join(counts) + ") counts",
                    *args,
                ).fetchone()[0]
            )
            pages = max(1, (total + 19) // 20)
            page = min(max(1, int(page)), pages)
            rows = query_rows(
                cursor.execute(
                    "SELECT * FROM ("
                    + " UNION ALL ".join(selects)
                    + ") events ORDER BY occurred_at DESC,source,event_id DESC LIMIT 20 OFFSET ?",
                    *args,
                    (page - 1) * 20,
                )
            )
            for row in rows:
                spec = self.sources[row["source"]]
                row["source_label"], row["latest_only"] = spec.label, spec.latest_only
        return {
            "rows": rows,
            "total": total,
            "page": page,
            "pages": pages,
            "page_size": 20,
            "as_of": snapshot.isoformat(),
            "sources": [
                {"key": key, "label": spec.label} for key, spec in self.sources.items()
            ],
        }

    def entry_details(self, source, event_id):
        """Fetch only a selected allowlisted record; never arbitrary SQL."""
        if source not in self.sources:
            raise ValueError("Jenis riwayat tidak tersedia.")
        spec = self.sources[source]
        rows = query_rows(
            self.store.connection.cursor().execute(
                "SELECT * FROM `"
                + spec.table
                + "` WHERE "
                + history_text("CAST(" + spec.key + " AS CHAR)")
                + "=? LIMIT 1",
                str(event_id),
            )
        )
        if not rows:
            raise ValueError("Catatan tidak ditemukan lagi. Muat ulang riwayat.")
        return {
            "record": rows[0],
            "latest_only": spec.latest_only,
            "source_label": spec.label,
        }
