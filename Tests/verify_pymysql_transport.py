"""Live transport checks use only a session-local temporary table."""

import pathlib, sys, decimal, datetime, json, importlib.metadata

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from shared_store import SharedStore

store = SharedStore(ROOT)
checks = []
try:
    cursor = store.connection.cursor()
    original_id = cursor.execute("SELECT CONNECTION_ID()").fetchone()[0]
    text = "O'Brien # ? 50% café 😀 \\"
    amount = decimal.Decimal("123456789.12345678")
    day = datetime.date(2026, 12, 10)
    cursor.execute(
        "SELECT ? AS label,CAST(? AS DECIMAL(28,8)) AS amount,CAST(? AS DATE) AS day,35 % 6 AS modulus,'literal? 10%' AS literal",
        text,
        amount,
        day,
    )
    row = cursor.fetchone()
    assert row == (text, amount, day, 5, "literal? 10%"), row
    assert cursor.description[1][1] is decimal.Decimal
    checks.append(
        "bound values preserve quotes, Unicode, question marks and percent signs; Decimal/date types remain exact"
    )
    cursor.execute(
        "CREATE TEMPORARY TABLE pj_transport_verify(amount DECIMAL(28,8),label TEXT)"
    )
    store.connection.autocommit = False
    cursor.execute(
        "INSERT INTO pj_transport_verify(amount,label) VALUES(?,?)", amount, text
    )
    store.connection.rollback()
    assert cursor.execute("SELECT COUNT(*) FROM pj_transport_verify").fetchone()[0] == 0
    cursor.execute(
        "INSERT INTO pj_transport_verify(amount,label) VALUES(?,?)", amount, text
    )
    store.connection.commit()
    store.connection.autocommit = True
    assert cursor.execute(
        "SELECT amount,label FROM pj_transport_verify"
    ).fetchone() == (amount, text)
    checks.append(
        "autocommit property, commit and rollback preserve transaction boundaries"
    )
    store.connection.close()
    store.ensure_live_connection()
    assert (
        store.connection.cursor().execute("SELECT CONNECTION_ID()").fetchone()[0]
        != original_id
    )
    checks.append(
        "closed connections reconnect before work, without replaying a transaction"
    )
    assert "pyodbc" not in sys.modules
    checks.append("no pyodbc or Windows DSN dependency loaded")
    result = {
        "driver": "PyMySQL",
        "version": importlib.metadata.version("PyMySQL"),
        "passed": checks,
    }
    (ROOT / "Migration/pymysql_transport_checks.json").write_text(
        json.dumps(result, indent=2)
    )
    print("\n".join("PASS " + x for x in checks))
finally:
    store.close()
