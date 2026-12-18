"""Offline checks for deferred choices and the step 358 regeneration boundary."""

import contextlib
import json
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from fixed_store import EARLY_STAGE_INPUTS
from sales_workflow import SalesWorkflow
from sales_panel import line_key


class DeferredChoicesTests(unittest.TestCase):
    def setUp(self):
        workflow = self.workflow = SalesWorkflow.__new__(SalesWorkflow)
        workflow.period = SimpleNamespace(year=2026, month=12)
        workflow.shared = Mock()
        workflow.database = Mock()
        workflow.exclusive_processing_lease = contextlib.nullcontext
        workflow.local_transaction = contextlib.nullcontext
        workflow.require_completed_report_for_tp_changes = Mock()
        workflow.search_tp_hierarchy_candidates = Mock(return_value=[
            dict(MRID=1, MRNAME="A", hierarchy_key="a"),
            dict(MRID=2, MRNAME="B", hierarchy_key="b"),
        ])
        workflow.write_workflow_log = Mock()
        workflow.record_pending_change = Mock()

    def test_outlet_saves_without_fork_or_report_update(self):
        w = self.workflow
        source = dict(tahun=2026, bulan=12, comid=1, disid=2, outid=3,
                      outlet="Outlet", rows=4, key="outlet")
        w.list_report_rows_without_tp = Mock(return_value=[source])
        w.save_direct_outlet_tp_for_blank = Mock()
        w.store_tp_assignment = Mock()
        w.apply_one_tp_assignment = Mock()
        self.assertEqual(w.save_manual_tp_assignment("outlet", "a"), {"rows_saved": 4})
        w.database.ensure_unpublished_workspace.assert_not_called()
        w.apply_one_tp_assignment.assert_not_called()
        w.save_direct_outlet_tp_for_blank.assert_called_once()
        w.store_tp_assignment.assert_called_once()
        w.write_workflow_log.assert_called_once()
        self.assertEqual(w.record_pending_change.call_args.args[:2], ("TP", "outlet"))

    def test_invoice_saves_original_quantities_without_fork(self):
        w = self.workflow
        rows = [dict(outlet="X", product=str(q), proid=q, quantity=q, nomor_faktur="N")
                for q in (7, 8)]
        w.panel_original_rows = Mock(return_value=rows)
        result = w.save_panel_allocations(line_key(rows[0]), [
            dict(hierarchy_key="a", quantity=7)
        ], True)
        self.assertEqual(result["saved"], 2)
        self.assertEqual(result["by_key"][line_key(rows[1])][0]["quantity"], 8)
        self.assertEqual(w.record_pending_change.call_count, 2)
        w.database.ensure_unpublished_workspace.assert_not_called()
        with self.assertRaises(ValueError):
            w.save_panel_allocations(line_key(rows[0]), [dict(hierarchy_key="a", quantity=6)])
        self.assertEqual(w.record_pending_change.call_count, 2)

    def test_regeneration_inputs(self):
        # Check the saved rules including nested SELECTs used by the exports.
        rules = json.loads((ROOT / "Source/business_rules.json").read_text(encoding="utf8"))
        queries = {q["name"].lower(): q["sql"].lower() for q in rules["queries"]}
        targets = [s["target"].lower() for s in rules["steps"] if int(s["seq"]) >= 358]
        targets.extend(["c_update_item_code", "c_update_id_erp", "c_update_sales_person"])
        visited = set()
        while targets:
            target = targets.pop()
            if target in visited:
                continue
            visited.add(target)
            sql = queries.get(target, "")
            for name in EARLY_STAGE_INPUTS:
                self.assertNotIn(name.lower(), sql, target)
                self.assertNotEqual(target, name.lower())
            targets.extend(name for name in queries if name in sql and name not in visited)
