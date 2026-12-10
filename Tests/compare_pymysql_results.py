"""Compare the PyMySQL run with the last verified ODBC run, by business rows."""

import pathlib, sys, json, collections

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Tests"))
import compare_reference as helper

w = helper.SalesWorkflow()
c = w.shared.connection.raw.cursor()
assert w.get_processing_state()["status"] == "COMPLETE"
reference = "720079383790"
current = w.database.namespace
assert current != reference
checks = []
for table in [
    "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull",
    "C_REPORT_HARIAN_QL_GP",
    "U_REPORT_QL2",
    "U_REPORT_QL1",
    "U_REPORT_N1",
    "E_Report_ERP",
]:
    physical, schema = c.execute(
        "SELECT physical_name,schema_json FROM pj_run_objects WHERE namespace=? AND logical_name=?",
        reference,
        table,
    ).fetchone()
    fields = [f["name"] for f in json.loads(schema) if f["name"].lower() != "slhid"]
    rows = c.execute(
        "SELECT "
        + ",".join("`" + f + "`" for f in fields)
        + " FROM `"
        + physical
        + "` WHERE run_id=?",
        reference,
    ).fetchall()
    actual = w.read_panel_rows("SELECT * FROM [" + table + "]")
    a = collections.Counter(tuple(helper.canonical(v) for v in row) for row in rows)
    b = collections.Counter(
        tuple(helper.canonical(row.get(f)) for f in fields) for row in actual
    )
    check = {
        "table": table,
        "reference_rows": len(rows),
        "pymysql_rows": len(actual),
        "match_at_8_decimals": a == b,
    }
    checks.append(check)
    print(check, flush=True)
result = {"reference_run": reference, "pymysql_run": current, "checks": checks}
(ROOT / "Migration/pymysql_full_comparison.json").write_text(
    json.dumps(result, indent=2)
)
w.close()
assert all(r["match_at_8_decimals"] for r in checks)
