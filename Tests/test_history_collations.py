"""Regression for histories unioned across legacy character sets/collations."""

import pathlib, sys, json, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
import pymysql
from shared_store import SharedStore
from global_history import GlobalHistory, HistorySource


class MixedHistoryTests(unittest.TestCase):
    def test_mixed_collations_paging_filters_and_details(self):
        store = SharedStore(ROOT)
        try:
            cursor = store.connection.cursor()
            history = GlobalHistory(store)
            sources = {}
            for number, (encoding, collation, label) in enumerate(
                [
                    ("latin1", "latin1_swedish_ci", "Café François"),
                    ("utf8mb4", "utf8mb4_general_ci", "Outlet — 中文 😀"),
                    ("utf8mb4", "utf8mb4_unicode_ci", "O'Brien ? 50%_ café"),
                ]
            ):
                table = "pj_test_history_" + str(number)
                cursor.execute(
                    "CREATE TEMPORARY TABLE "
                    + table
                    + " (id INT PRIMARY KEY,created DATETIME(6),label VARCHAR(150),event VARCHAR(20)) CHARACTER SET "
                    + encoding
                    + " COLLATE "
                    + collation
                )
                cursor.execute(
                    "INSERT INTO " + table + " VALUES(?, '2026-12-01 12:00:00',?,?)",
                    number,
                    label,
                    "ERROR" if number == 1 else "OK",
                )
                sources["s" + str(number)] = HistorySource(
                    "Source " + str(number),
                    table,
                    "id",
                    "created",
                    "event",
                    "label",
                    "label",
                    severity="CASE WHEN event='ERROR' THEN 'error' ELSE 'info' END",
                    searchable=("label",),
                )
            # Prove the fixture recreates the failure before using the normalized query.
            with self.assertRaises(pymysql.OperationalError) as error:
                cursor.execute(
                    "SELECT label FROM pj_test_history_1 UNION ALL SELECT label FROM pj_test_history_2"
                )
            self.assertEqual(error.exception.args[0], 1271)
            history.sources = sources
            result = history.list_entries(date_from="2026-12-01", date_to="2026-12-01")
            self.assertEqual(result["total"], 3)
            self.assertEqual(
                {row["summary"] for row in result["rows"]},
                {"Café François", "Outlet — 中文 😀", "O'Brien ? 50%_ café"},
            )
            self.assertEqual(history.list_entries(search="😀")["total"], 1)
            self.assertEqual(history.list_entries(search="O'Brien ? 50%_")["total"], 1)
            self.assertEqual(history.list_entries(errors_only=True)["total"], 1)
            self.assertEqual(history.list_entries(date_from="2026-12-02")["total"], 0)
            for row in result["rows"]:
                detail = history.entry_details(row["source"], row["event_id"])
                self.assertEqual(detail["record"]["label"], row["summary"])
        finally:
            store.close()  # Session-local fixtures disappear automatically.

    def test_live_history_pages_and_filters(self):
        store = SharedStore(ROOT)
        try:
            history = GlobalHistory(store)
            first = history.list_entries()
            second = history.list_entries(page=2, as_of=first["as_of"])
            self.assertEqual(len(first["rows"]), 20)
            self.assertEqual(len(second["rows"]), 20)
            self.assertFalse(
                {(r["source"], r["event_id"]) for r in first["rows"]}
                & {(r["source"], r["event_id"]) for r in second["rows"]}
            )
            self.assertTrue(
                all(
                    r["severity"] == "error"
                    for r in history.list_entries(errors_only=True)["rows"]
                )
            )
            for source in history.sources:
                history.list_entries(source=source, search="sales")
            (ROOT / "Migration/global_history_collation_checks.json").write_text(
                json.dumps(
                    {
                        "passed": True,
                        "live_total": first["total"],
                        "page_size": 20,
                        "sources": list(history.sources),
                        "mixed_fixture_collations": [
                            "latin1_swedish_ci",
                            "utf8mb4_general_ci",
                            "utf8mb4_unicode_ci",
                        ],
                    },
                    indent=2,
                )
            )
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
