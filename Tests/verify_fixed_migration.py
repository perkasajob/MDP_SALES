"""Compare every saved final dataset and Panel baseline to pre-migration tables."""

import pathlib, sys, json, hashlib, collections, decimal, datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from shared_store import SharedStore

s = SharedStore(ROOT)
c = s.connection.cursor()
results = []
for ns, logical, old, schema in c.execute(
    "SELECT namespace,logical_name,physical_name,schema_json FROM pj_sales_quantum_v2_archive_20261210.pj_v2_objects WHERE materialized=1 AND (logical_name LIKE 'PANEL_BASE_%' OR logical_name IN ('C_REPORT_HARIAN_QL_BEF_GP_Ecatnull','C_REPORT_HARIAN_QL_GP','U_REPORT_QL2','U_REPORT_QL1','U_REPORT_N1','E_Report_ERP','WFState'))"
).fetchall():
    fixed = c.execute(
        "SELECT physical_name FROM pj_run_objects WHERE namespace=? AND logical_name=?",
        ns,
        logical,
    ).fetchone()[0]
    fields = [f["name"] for f in json.loads(schema)]
    cols = ",".join("`" + f + "`" for f in fields)
    scope = "workspace_id" if logical == "WFState" else "run_id"

    def snapshot(sql, args=()):
        cur = s.connection.cursor().execute(sql, *args)
        counter = collections.Counter()
        while True:
            rows = cur.fetchmany(1000)
            if not rows:
                break
            for row in rows:
                counter[
                    hashlib.sha256(
                        json.dumps(list(row), default=str, ensure_ascii=False).encode()
                    ).digest()
                ] += 1
        return counter

    a = snapshot("SELECT " + cols + " FROM `pj_sales_quantum_v2_archive_20261210`.`" + old + "`")
    b = snapshot(
        "SELECT " + cols + " FROM `" + fixed + "` WHERE `" + scope + "`=?", (ns,)
    )
    assert a == b, (ns, logical)
    results.append(
        {"run_id": ns, "dataset": logical, "rows": sum(a.values()), "exact_match": True}
    )
(ROOT / "Migration/fixed_table_comparison.json").write_text(
    json.dumps(results, indent=2)
)
print("Exact saved-data matches:", len(results))
s.close()
