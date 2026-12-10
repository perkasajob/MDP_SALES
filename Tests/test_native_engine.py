"""Regression tests for financial transfers, CSV parsing and manual decisions."""

import csv
import io
import pathlib
import sys
import unittest
from decimal import Decimal as D

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from distributor_csv import HEADER_MAP, parse_distributor_csv
from customer_details import HEADERS, parse_customer_details
from sales_panel import (
    validate_allocations,
    split_source_row,
    identify_original_lines,
    line_key,
)
from sql_compiler import normalize_business_sql, BusinessSQLCompiler
from relational_store import RelationalDatabase


class NativeRulesTests(unittest.TestCase):
    def test_literals_are_not_rewritten(self):
        sql = normalize_business_sql(
            'SELECT "NAME #2220870 ! pYear" AS n WHERE a=[pYear] AND d>=#2026-11-01#',
            {"pYear": 2026},
        )
        self.assertIn("'NAME #2220870 ! pYear'", sql)
        self.assertIn("a=2026", sql)
        self.assertIn("'2026-11-01'", sql)

    def test_audit_fields_are_excluded_from_business_star(self):
        class Catalog:
            schemas = {
                "Sales": [
                    {"name": "invoice", "type": 10},
                    {"name": "amount", "type": 20},
                ]
            }
            resolve = lambda self, n: "pj_work_sales"
            known_physical = lambda self, n: "pj_work_sales"

        sql, _, _ = BusinessSQLCompiler(Catalog()).compile("SELECT * FROM Sales")
        self.assertIn("`invoice`", sql)
        self.assertIn("`amount`", sql)
        self.assertNotIn("*", sql)
        self.assertNotIn("modified", sql)

    def test_inline_query_keeps_join_and_inherits_period(self):
        from types import SimpleNamespace

        class Catalog:
            period = SimpleNamespace(year=2026, month=12)
            schemas = {
                "Source": [{"name": "id", "type": 4}, {"name": "tahun", "type": 4}],
                "Map": [{"name": "id", "type": 4}],
            }
            physical = {"source": "pj_source", "map": "pj_map"}
            queries = {
                "q": {
                    "type": 0,
                    "sql": "PARAMETERS pYear Long; SELECT id FROM Source WHERE tahun=pYear",
                }
            }

            def resolve(self, name):
                return self.physical[name.casefold()]

            def known_physical(self, name):
                return self.physical.get(name.casefold())

        sql, _, _ = BusinessSQLCompiler(Catalog()).compile(
            "SELECT x.id FROM (Q AS x LEFT JOIN Map AS m ON x.id=m.id) WHERE m.id Is Null"
        )
        self.assertIn("2026", sql)
        self.assertNotIn("pYear", sql)
        self.assertIn("LEFT JOIN", sql)
        self.assertIn("`m`", sql)

    def test_panel_conserves_signed_quantity_and_money(self):
        candidates = {
            "a": {"MRID": 1, "MRNAME": "TP 1"},
            "b": {"MRID": 2, "MRNAME": "TP 2"},
        }
        for person in candidates.values():
            for level in ("SPV", "DM", "AM", "RM", "SM", "GSM"):
                person[level + "ID"] = 100 + person["MRID"]
                person[level + "NAME"] = "Manager"
        for sign in (1, -1):
            source = {
                "quantity": 3 * sign,
                "bonus": D(".1") * sign,
                "value": D("100.01") * sign,
                "diskon": D("2.03") * sign,
                "value_net": D("97.98") * sign,
                "hnr": D("33.33666666"),
                "TPID": 0,
                "TP": None,
                "DMID": None,
                "DM": None,
                "Sales Person": None,
            }
            allocations = validate_allocations(
                source["quantity"],
                [
                    {"hierarchy_key": "a", "quantity": sign},
                    {"hierarchy_key": "b", "quantity": 2 * sign},
                ],
                candidates,
            )
            result = split_source_row(
                source, allocations, candidates, {1: "AREA1_QL2", 2: "AREA2_QL2"}
            )
            for field in ("quantity", "bonus", "value", "diskon", "value_net"):
                self.assertEqual(sum(r[field] for r in result), source[field])
            self.assertTrue(all(r["hnr"] == source["hnr"] for r in result))
            self.assertEqual([r["TPID"] for r in result], [1, 2])
            self.assertEqual(result[0]["DMID"], 101)
        with self.assertRaises(ValueError):
            validate_allocations(3, [{"hierarchy_key": "a", "quantity": 2}], candidates)
        with self.assertRaises(ValueError):
            validate_allocations(
                3,
                [
                    {"hierarchy_key": "a", "quantity": 1},
                    {"hierarchy_key": "a", "quantity": 2},
                ],
                candidates,
            )

    def test_identical_invoice_lines_keep_distinct_panel_keys(self):
        rows = identify_original_lines(
            [{"slhid": 1, "quantity": 2}, {"slhid": 2, "quantity": 2}]
        )
        self.assertNotEqual(line_key(rows[0]), line_key(rows[1]))

    def test_csv_preview_uses_invoice_period_and_checks_totals(self):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        headers = list(HEADER_MAP)
        writer.writerow(headers)
        values = [
            "1601",
            "2026-11-30",
            "000123",
            "00140",
            "Product",
            "B1",
            "0000264616",
            "Customer",
            "Address, one",
            "PO",
            "00001",
            "2",
            "100.01",
            "98.01",
        ]
        writer.writerow(values)
        footer = [""] * len(headers)
        for heading, value in [
            ("Qty - Transaction", "2"),
            ("Value - Transaction", "100.01"),
            ("ID Net Value Principal - Transaction", "98.01"),
        ]:
            footer[headers.index(heading)] = value
        writer.writerow(footer)
        records, summary = parse_distributor_csv(output.getvalue().encode())
        self.assertEqual(summary["latest_billing_date"], "2026-11-30")
        self.assertEqual(summary["periods"], ["2026-11"])
        self.assertEqual(records[0]["NO_FAKTUR"], "000123")
        self.assertEqual(records[0]["KODE_LANG"], "264616")
        self.assertEqual(records[0]["ALAMAT_LAN"], "Address, one")
        with self.assertRaises(ValueError):
            parse_distributor_csv(
                output.getvalue().replace("98.01\r\n", "99.01\r\n", 1).encode()
            )

    def test_customer_ambiguities_require_review(self):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(HEADERS)
        writer.writerow(
            [
                "1",
                "000123",
                "Outlet A",
                "",
                "SA1",
                "C1",
                "C2",
                "Address A",
                "",
                "123",
                "City",
                "District",
            ]
        )
        writer.writerow(
            [
                "1",
                "000123",
                "Outlet B",
                "",
                "SA2",
                "C1",
                "C2",
                "Address A",
                "",
                "123",
                "City",
                "District",
            ]
        )
        records, summary = parse_customer_details(output.getvalue().encode())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["customer_code"], "123")
        self.assertEqual(records[0]["name"], "")
        self.assertEqual(records[0]["sa_groups"], ["SA1", "SA2"])
        self.assertEqual(
            records[0]["field_conflicts"]["name"], ["Outlet A", "Outlet B"]
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
