"""Read-only HTTP smoke test for the independently running V2 dashboard."""

import base64, json, pathlib, re, urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:56659"
page = urllib.request.urlopen(BASE).read().decode()
token = re.search(r'name="local-token" content="([^"]+)"', page)[1]
checks = []


def post(action, data=None):
    request = urllib.request.Request(
        BASE + "/api/" + action,
        json.dumps(data or {}).encode(),
        {"Content-Type": "application/json", "X-Local-Token": token},
    )
    return json.load(urllib.request.urlopen(request, timeout=180))


for path in [
    "/",
    "/structure",
    "/outlet-matching",
    "/history",
    "/dashboard.js",
    "/dashboard.css",
    "/outlet-tp.js",
]:
    assert urllib.request.urlopen(BASE + path).status == 200
    checks.append(path)
state = json.load(urllib.request.urlopen(BASE + "/api/status"))
assert state["status"] == "COMPLETE" and not state["busy"], state
assert state["period"]["year"] == 2026 and state["period"]["month"] == 12
assert state["period"]["output_folder"] == str(ROOT / "Output"), state["period"]
# Uploaded sales grow through the month. Compare against saved baselines,
# rather than hard-coding the row count from an earlier upload.
import sys

sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from shared_store import SharedStore

store = SharedStore(ROOT)
try:
    cursor = store.connection.cursor()
    periods = cursor.execute(
        "SELECT p.tahun,p.bulan,(SELECT COUNT(*) FROM pj_sales_base b WHERE b.run_id=p.run_id COLLATE utf8mb4_unicode_ci AND b.nomor_faktur IS NOT NULL AND b.quantity<>0) FROM pj_report_periods p ORDER BY p.tahun DESC,p.bulan DESC LIMIT 2"
    ).fetchall()
finally:
    store.close()
for year, month, count in sorted(periods):
    panel = post(
        "panel_search", {"year": year, "month": month, "field": "outlet", "search": ""}
    )
    assert len(panel) == count, (month, len(panel))
    blank = post("tp_queue", {"year": year, "month": month})
    assert isinstance(blank, list)
    tp = post("tp_search", {"year": year, "month": month, "search": "NUR"})
    assert len(tp) > 0
    structure = post("structure_load", {"year": year, "month": month})
    assert len(structure["rows"]) > 0
    checks.append(
        f"saved {year}-{month:02d}: Panel {len(panel)}, blanks {len(blank)}, TP autocomplete and structure"
    )
options = post("outlet_tp_options")
assert options["divisions"] and options["people"]
outlets = post("outlet_tp_search", {"search": "", "unassigned": False})
assert outlets["rows"]
matching = post("outlet_editor_search", {"search": ""})
assert matching
people = post("salesperson_search", {"role": "MR", "search": "NUR"})
assert people
history = post("global_history", {"page": 1})
assert len(history["rows"]) <= 20
if history["pages"] > 1:
    second = post("global_history", {"page": 2, "as_of": history.get("as_of")})
    assert len(second["rows"]) <= 20
checks.append("outlet assignment, outlet matching, directory and paged global history")
for filename, action in [
    ("Invoice List Report (17).csv", "csv_preview"),
    ("Customer Details (8).csv", "customer_details_preview"),
]:
    path = pathlib.Path(r"C:\Users\PJoB\Downloads") / filename
    if path.exists():
        preview = post(
            action,
            {
                "filename": filename,
                "content": base64.b64encode(path.read_bytes()).decode(),
            },
        )
        assert preview["upload_id"]
        checks.append(filename + " real-file preview (not imported)")
(ROOT / "Migration/http_checks.json").write_text(
    json.dumps({"passed": checks}, indent=2)
)
for check in checks:
    print("PASS", check, flush=True)
