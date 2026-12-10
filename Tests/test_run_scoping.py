"""Run-boundary regression checks; no MySQL connection required."""

import pathlib, sys, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Source"))
import bootstrap
from run_scoping import ScopedConnection


class Cursor:
    def execute(self, sql, *args):
        self.sql = sql
        self.args = args
        return self


class Raw:
    def __init__(self):
        self.last = Cursor()

    def cursor(self):
        return self.last


class Catalog:
    namespace = "run_a"
    catalog = {
        "Sales": {"physical": "pj_sales_result"},
        "Base": {"physical": "pj_sales_base"},
    }


class ScopeTests(unittest.TestCase):
    def rewrite(self, sql, *args):
        raw = Raw()
        ScopedConnection(raw, Catalog()).cursor().execute(sql, *args)
        return raw.last.sql

    def test_reads_filter_each_side(self):
        s = self.rewrite(
            "SELECT r.quantity,b.quantity FROM pj_sales_result r JOIN pj_sales_base b ON r.sl hid=b.slhid".replace(
                "sl hid", "slhid"
            )
        )
        self.assertEqual(s.count("'run_a'"), 2)

    def test_insert_values_and_select_receive_run(self):
        for sql in (
            "INSERT INTO pj_sales_result(quantity) VALUES (?)",
            "INSERT INTO pj_sales_result(quantity) SELECT quantity FROM pj_sales_base",
        ):
            s = self.rewrite(sql, 1) if "?" in sql else self.rewrite(sql)
            self.assertIn("`run_id`", s)
            self.assertIn("'run_a'", s)

    def test_update_and_delete_are_constrained(self):
        for sql in (
            "UPDATE pj_sales_result SET quantity=0",
            "DELETE FROM pj_sales_result",
        ):
            self.assertIn("'run_a'", self.rewrite(sql))

    def test_left_join_scope_stays_on_join(self):
        s = self.rewrite(
            "UPDATE pj_sales_result r LEFT JOIN pj_sales_base b ON r.slhid=b.slhid SET r.quantity=COALESCE(b.quantity,0)"
        )
        self.assertIn("`b`.`run_id`", s)
        self.assertIn("`r`.`run_id`", s)
        self.assertNotIn("`b`.`run_id`", s.split("WHERE")[-1])

    def test_nested_join_alias_is_preserved(self):
        s = self.rewrite(
            "SELECT r.quantity FROM (pj_sales_result r LEFT JOIN pj_sales_base b ON r.slhid=b.slhid) WHERE b.slhid IS NULL"
        )
        self.assertIn("LEFT JOIN", s)
        self.assertIn("AS `b`", s)
        self.assertEqual(s.count("'run_a'"), 2)

    def test_master_tables_are_unchanged(self):
        s = "UPDATE pj_outlet_tp SET tpid=? WHERE outid=?"
        self.assertEqual(self.rewrite(s, 1, 2), s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
