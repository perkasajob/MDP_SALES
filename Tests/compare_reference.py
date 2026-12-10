"""Compare V2 typed results to read-only completed working-version snapshots."""

import collections
import datetime as dt
import decimal
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from sales_workflow import SalesWorkflow
from relational_store import decode_record


def canonical(value):
    if isinstance(value, (int, float, decimal.Decimal)) and not isinstance(value, bool):
        return str(
            decimal.Decimal(str(value))
            .quantize(decimal.Decimal("0.00000001"))
            .normalize()
        )
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=None).isoformat()
    if isinstance(value, dt.date):
        return dt.datetime.combine(value, dt.time()).isoformat()
    return value


def compare(workflow, year, month):
    cursor = workflow.shared.connection.cursor()
    selected = cursor.execute(
        "SELECT namespace FROM pj_process_runs WHERE tahun=? AND bulan=? AND status='COMPLETE' ORDER BY created DESC LIMIT 1",
        year,
        month,
    ).fetchone()
    if not selected:
        raise ValueError("No completed V2 result for this period.")
    workflow.database.use_workspace(selected[0])
    workflow.period = workflow.get_saved_processing_period()
    workflow.database.period = workflow.period
    control = ROOT / "Reference" / f"control_{year}_{month:02d}"
    run = cursor.execute(
        "SELECT run_id FROM pj_sales_quantum.pj_processing_runs WHERE tahun=? AND bulan=? AND status='COMPLETE' ORDER BY modified DESC LIMIT 1",
        year,
        month,
    ).fetchone()
    if not run and not control.is_dir():
        raise ValueError("No completed legacy reference for this period.")
    summary = {
        "period": f"{year}-{month:02d}",
        "reference_run": "read_only_control" if control.is_dir() else run[0],
        "v2_namespace": workflow.database.namespace,
        "objects": [],
    }
    tables = [
        "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull",
        "C_REPORT_HARIAN_QL_GP",
        "U_REPORT_QL2",
        "U_REPORT_QL1",
        "U_REPORT_N1",
        "E_Report_ERP",
    ]
    for table in tables:
        if control.is_dir():
            original = [
                decode_record(line)
                for line in (control / (table + ".jsonl"))
                .read_text(encoding="utf-8")
                .splitlines()
            ]
        else:
            original = [
                decode_record(r[0])
                for r in cursor.execute(
                    "SELECT row_json FROM pj_sales_quantum.pj_result_rows WHERE run_id=? AND object_name=? ORDER BY row_no",
                    run[0],
                    table,
                ).fetchall()
            ]
        if not original:
            exists = (
                True
                if control.is_dir()
                else cursor.execute(
                    "SELECT row_count FROM pj_sales_quantum.pj_result_objects WHERE run_id=? AND object_name=?",
                    run[0],
                    table,
                ).fetchone()
            )
            if not exists:
                continue
        current = workflow.read_panel_rows("SELECT * FROM [" + table + "]")
        fields = (
            list(original[0])
            if original
            else [f["name"] for f in workflow.database.schemas[table]]
        )
        changes = {}
        for field in fields:
            a = collections.Counter(canonical(r.get(field)) for r in original)
            b = collections.Counter(canonical(r.get(field)) for r in current)
            if a != b:
                changes[field] = {
                    "missing": sum((a - b).values()),
                    "extra": sum((b - a).values()),
                    "examples_old": list((a - b).keys())[:3],
                    "examples_new": list((b - a).keys())[:3],
                }
        a = collections.Counter(
            tuple(canonical(row.get(field)) for field in fields) for row in original
        )
        b = collections.Counter(
            tuple(canonical(row.get(field)) for field in fields) for row in current
        )
        entry = {
            "table": table,
            "reference_rows": len(original),
            "v2_rows": len(current),
            "exact_rows_at_8_decimals": a == b,
            "changed_columns": changes,
        }
        # slhid is a generated per-run line number, not a persistent invoice
        # identity. Preserve the strict comparison above and ALSO compare the
        # complete business row, so a different numbering order cannot hide
        # a customer/product/amount association error.
        business_fields = [field for field in fields if field.casefold() != "slhid"]
        business_counter = lambda rows: collections.Counter(
            tuple(canonical(row.get(field)) for field in business_fields)
            for row in rows
        )
        entry["business_rows_match_at_8_decimals"] = business_counter(
            original
        ) == business_counter(current)
        entry["excluded_generated_fields"] = ["slhid"] if "slhid" in fields else []
        entry["strict_unmatched_rows"] = sum((a - b).values())
        summary["objects"].append(entry)
    return summary


if __name__ == "__main__":
    year, month = map(int, sys.argv[1:3])
    workflow = SalesWorkflow()
    try:
        result = compare(workflow, year, month)
        path = ROOT / "Migration" / f"comparison_{year}_{month:02d}.json"
        path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        for entry in result["objects"]:
            print(
                entry["table"],
                entry["reference_rows"],
                entry["v2_rows"],
                "changed:",
                ",".join(entry["changed_columns"]),
                "business rows match:",
                entry["business_rows_match_at_8_decimals"],
            )
        if not all(
            entry["business_rows_match_at_8_decimals"] for entry in result["objects"]
        ):
            raise SystemExit(1)
    finally:
        workflow.close()
