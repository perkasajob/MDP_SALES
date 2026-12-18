"""Regression for supplied ad-hoc SQL parameters used by Outlet Blanks/TENDER."""

import pathlib, sys, unittest, types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from relational_store import Query
from sales_workflow import SalesWorkflow
from sql_compiler import normalize_business_sql


class ParameterBindingTests(unittest.TestCase):
    def bind(self, sql, values):
        query = Query(None, sql)
        owner = types.SimpleNamespace(period=types.SimpleNamespace(year=2026, month=12))
        SalesWorkflow.bind_query_parameters(owner, query, values)
        return query

    def test_blank_outlet_parameters_need_no_declaration(self):
        query = self.bind(
            "SELECT 1 WHERE y=[pYear] AND m=[pMonth] AND c=[pCompany] AND o=[pOutlet]",
            {"pCompany": 1, "pOutlet": 123},
        )
        self.assertEqual(
            {k.lower(): v for k, v in query.values().items()},
            {"pyear": 2026, "pmonth": 12, "pcompany": 1, "poutlet": 123},
        )
        sql = normalize_business_sql(query.SQL, query.values())
        self.assertIn("c=1", sql)
        self.assertIn("o=123", sql)

    def test_case_variants_reuse_declared_parameter(self):
        query = self.bind(
            "PARAMETERS pCompany Double; SELECT 1 WHERE c=pCompany", {"[PCOMPANY]": 20}
        )
        self.assertEqual(len(query.Parameters), 1)
        self.assertEqual(query.values()["pCompany"], 20)

    def test_tender_parameters_preserve_quoted_values(self):
        query = self.bind(
            "SELECT 'pInvoice' AS label WHERE c=[pCompany] AND d=[pDistributor] AND i=[pInvoice] AND p=[pProduct]",
            {"pCompany": 1, "pDistributor": 2, "pInvoice": "INV'0001", "pProduct": 3},
        )
        sql = normalize_business_sql(query.SQL, query.values())
        self.assertIn("'pInvoice' AS label", sql)
        self.assertIn("i='INV''0001'", sql)
        self.assertNotIn("[pCompany]", sql)
        self.assertNotIn("[pProduct]", sql)


if __name__ == "__main__":
    unittest.main(verbosity=2)
