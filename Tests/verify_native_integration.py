"""Integration checks use disposable typed tables; no business decisions change."""

import copy, json, pathlib, sys, uuid, decimal

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from sales_workflow import SalesWorkflow
from relational_store import identifier
from sales_panel import identify_original_lines, line_key

workflow = SalesWorkflow()
db = workflow.database
c = workflow.shared.connection.cursor()
saved = db.namespace
checks = []
namespace = uuid.uuid4().hex[:12]
try:
    source = next(
        r
        for r in workflow.read_panel_rows(
            "SELECT * FROM C_REPORT_HARIAN_QL_BEF_GP_Ecatnull"
        )
        if r["quantity"] > 1
    )
    candidates = workflow.search_tp_hierarchy_candidates()[:2]
    schema = copy.deepcopy(db.schemas["C_REPORT_HARIAN_QL_BEF_GP_Ecatnull"])
    state = workflow.get_processing_state().copy()
    state["next_step"] = 1
    c.execute(
        "INSERT INTO pj_process_runs(namespace,status,tahun,bulan) VALUES(?,'INITIALIZING',?,?)",
        namespace,
        workflow.period.year,
        workflow.period.month,
    )
    db.namespace = namespace
    db.schemas = {}
    db.physical = {}
    db.materialized = set()
    db.views = {}
    db.create_table("WFState", db.reference_schemas["WFState"])
    db.insert_many("WFState", [state])
    db.create_table(
        "TEST_ATOMIC",
        [
            {
                "name": "amount",
                "type": 20,
                "precision": 28,
                "scale": 8,
                "attributes": 0,
            },
            {"name": "key_text", "type": 10, "size": 30, "attributes": 0},
        ],
    )
    db.queries["test_append"] = {
        "name": "TEST_APPEND",
        "sql": "INSERT INTO TEST_ATOMIC (amount) SELECT 1.25 AS amount",
        "type": 64,
    }
    workflow._state_namespace = None
    step = {"kind": "query", "target": "TEST_APPEND"}
    try:
        with workflow.atomic_processing_step(step):
            workflow.database.Execute(
                "INSERT INTO TEST_ATOMIC (amount) SELECT 1.25 AS amount"
            )
            workflow.update_processing_state(next_step=2)
            raise RuntimeError("controlled interruption before commit")
    except RuntimeError:
        pass
    assert workflow.count_rows("TEST_ATOMIC") == 0
    assert int(workflow.get_processing_state()["next_step"]) == 1
    with workflow.atomic_processing_step(step):
        workflow.database.Execute(
            "INSERT INTO TEST_ATOMIC (amount) SELECT 1.25 AS amount"
        )
        workflow.update_processing_state(next_step=2)
    assert workflow.count_rows("TEST_ATOMIC") == 1
    assert int(workflow.get_processing_state()["next_step"]) == 2
    checks.append("row changes and checkpoint roll back/commit together")
    workflow.database.Execute("UPDATE TEST_ATOMIC SET amount=74")
    workflow.database.Execute("UPDATE TEST_ATOMIC SET key_text=amount")
    assert workflow.read_rows("SELECT key_text FROM TEST_ATOMIC")[0]["key_text"] == "74"
    checks.append("numeric-to-text updates preserve canonical master lookup keys")
    # Exercise the actual MySQL split writer without changing pj_sales_panel.
    table = "C_REPORT_HARIAN_QL_BEF_GP_Ecatnull"
    db.create_table(table, schema)
    db.insert_many(table, [source])
    original = identify_original_lines([source.copy()])[0]
    decision = {
        "key": line_key(original),
        "quantity": str(source["quantity"]),
        "allocations": [
            {"hierarchy_key": candidates[0]["hierarchy_key"], "quantity": 1},
            {
                "hierarchy_key": candidates[1]["hierarchy_key"],
                "quantity": int(source["quantity"]) - 1,
            },
        ],
    }
    workflow.load_panel_decisions = lambda: [decision]
    workflow.search_tp_hierarchy_candidates = lambda *a: candidates
    # A tiny typed label master supplies the same reporting labels as production.
    db.create_table("C_Sales_Person", db.reference_schemas["C_Sales_Person"])
    db.insert_many(
        "C_Sales_Person",
        [
            {"TPID": int(p["MRID"]), "Nama Sales": p["MRNAME"], "SP": "AREA" + str(i)}
            for i, p in enumerate(candidates)
        ],
    )
    workflow.apply_panel_allocations()
    split = workflow.read_panel_rows("SELECT * FROM [" + table + "]")
    assert len(split) == 2
    for field in ("quantity", "bonus", "value", "diskon", "value_net"):
        if source[field] is not None:
            assert sum(
                decimal.Decimal(str(r[field])) for r in split
            ) == decimal.Decimal(str(source[field])), field
    assert {int(r["TPID"]) for r in split} == {int(p["MRID"]) for p in candidates}
    checks.append(
        "Panel writes two typed rows, changes full TP chain and conserves all amounts"
    )
    audit = {
        r[0]
        for r in c.execute(
            "SHOW COLUMNS FROM " + identifier(db.resolve(table))
        ).fetchall()
    }
    assert {"created", "modified"} <= audit
    assert "created" not in split[0] and "modified" not in split[0]
    checks.append(
        "server timestamps retained but excluded from business and Excel columns"
    )
    forbidden = [
        n
        for n in sys.modules
        if n.split(".")[0] in ("win32com", "pythoncom", "pywintypes")
    ]
    assert not forbidden, forbidden
    checks.append("runtime loads no Access or COM modules")
    (ROOT / "Migration/native_integration_checks.json").write_text(
        json.dumps({"passed": checks, "access_modules": forbidden}, indent=2)
    )
    print("\n".join("PASS " + s for s in checks))
finally:
    workflow.shared.connection.autocommit = True
    # Purge only this fixture run, never a shared fixed table.
    raw = workflow.shared.connection.raw.cursor()
    for logical, physical in raw.execute(
        "SELECT logical_name,physical_name FROM pj_run_objects WHERE namespace=?",
        namespace,
    ).fetchall():
        scope = "workspace_id" if logical in ("WFState", "WFLog") else "run_id"
        raw.execute(
            "DELETE FROM "
            + identifier(physical)
            + " WHERE "
            + identifier(scope)
            + "=?",
            namespace,
        )
    raw.execute("DELETE FROM pj_run_objects WHERE namespace=?", namespace)
    raw.execute("DELETE FROM pj_process_runs WHERE namespace=?", namespace)
    db.use_workspace(saved)
    workflow.close()
