"""Verify immutable publication, regeneration and protected run cleanup."""

import pathlib, sys, json, uuid, collections

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from sales_workflow import SalesWorkflow
from run_retention import delete_obsolete_run

w = SalesWorkflow(
    report_progress=lambda d: print(json.dumps(d, default=str), flush=True)
)
c = w.shared.connection.raw.cursor()
checks = []
try:
    published = c.execute(
        "SELECT run_id FROM pj_report_periods WHERE tahun=2026 AND bulan=12"
    ).fetchone()[0]
    fields = [
        f["name"] for f in w.database.schemas["C_REPORT_HARIAN_QL_BEF_GP_Ecatnull"]
    ]
    fingerprint = lambda: collections.Counter(
        tuple(str(row.get(f)) for f in fields)
        for row in w.read_panel_rows("SELECT * FROM C_REPORT_HARIAN_QL_BEF_GP_Ecatnull")
    )
    before = fingerprint()
    table_count = c.execute(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()"
    ).fetchone()[0]
    with w.exclusive_processing_lease():
        draft = w.database.ensure_unpublished_workspace()
    assert draft != published
    assert (
        c.execute(
            "SELECT run_id FROM pj_report_periods WHERE tahun=2026 AND bulan=12"
        ).fetchone()[0]
        == published
    )
    assert fingerprint() == before
    checks.append(
        "fork preserves every report row and leaves published pointer unchanged"
    )
    fixture = uuid.uuid4().hex[:12]
    c.execute(
        "INSERT INTO pj_process_runs(namespace,status,tahun,bulan) VALUES(?,'FAILED',2099,1)",
        fixture,
    )
    c.execute(
        "INSERT INTO pj_sales_result(run_id,nomor_faktur) VALUES(?,?)",
        fixture,
        "RETENTION_TEST",
    )
    delete_obsolete_run(w, fixture)
    assert not c.execute(
        "SELECT 1 FROM pj_sales_result WHERE run_id=?", fixture
    ).fetchone()
    assert (
        c.execute(
            "SELECT COUNT(*) FROM pj_sales_result WHERE run_id=?", published
        ).fetchone()[0]
        == 541
    )
    november = c.execute(
        "SELECT run_id FROM pj_report_periods WHERE tahun=2026 AND bulan=11"
    ).fetchone()[0]
    try:
        delete_obsolete_run(w, november)
        raise AssertionError("Published run cleanup unexpectedly allowed")
    except ValueError:
        pass
    checks.append(
        "obsolete-run cleanup deletes only its rows and refuses published reports"
    )
    w.update_processing_state(output_folder=str(ROOT / "Output"))
    w.period = w.get_saved_processing_period()
    w.database.period = w.period
    w.regenerate_reports_after_tp_assignment()
    assert w.get_processing_state()["status"] == "COMPLETE"
    assert fingerprint() == before
    assert (
        c.execute(
            "SELECT run_id FROM pj_report_periods WHERE tahun=2026 AND bulan=12"
        ).fetchone()[0]
        == draft
    )
    assert (
        c.execute(
            "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()"
        ).fetchone()[0]
        == table_count
    )
    checks.append(
        "regeneration is idempotent, publishes the completed draft and creates no new tables"
    )
    (ROOT / "Migration/fixed_regeneration_checks.json").write_text(
        json.dumps(
            {"passed": checks, "previous_run": published, "new_run": draft}, indent=2
        )
    )
    print(checks)
finally:
    w.close()
