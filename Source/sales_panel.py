"""Shared manual sales allocation; source quantities and money are conserved."""

import collections
import decimal
import hashlib
import json
from tp_assignment import canonical_identifier, REPORT_TABLE, KEY_FIELDS

D = decimal.Decimal
IDENTITY = KEY_FIELDS + ("nomor_faktur", "proid", "slhid")
# Amounts are additive. Unit prices and percentage rates must not be divided.
AMOUNTS = ("quantity", "bonus", "value", "diskon", "value_net")


def line_key(row):
    if "_panel_key" in row:
        return row["_panel_key"]
    # Generated slhid changes on a full run. Use original business values
    # instead, with an occurrence number to retain legitimate duplicate lines.
    fields = KEY_FIELDS + (
        "nomor_faktur",
        "proid",
        "quantity",
        "hnr",
        "value",
        "value_net",
        "diskon",
        "bonus",
        "realokasi",
    )
    values = [canonical_identifier(row.get(k)) for k in fields]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def identify_original_lines(rows):
    counts = collections.Counter()
    for row in sorted(rows, key=lambda r: D(str(r.get("slhid") or 0))):
        fingerprint = line_key(row)
        ordinal = counts[fingerprint]
        counts[fingerprint] += 1
        row["_panel_key"] = hashlib.sha256(
            (fingerprint + ":" + str(ordinal)).encode()
        ).hexdigest()
    return rows


def validate_allocations(quantity, allocations, candidates):
    """Require unique valid TPs, integral signed quantities and an exact total."""
    original = D(str(quantity))
    if not original or original != original.to_integral_value():
        raise ValueError("Panel memerlukan quantity asli bulat dan bukan nol.")
    if not allocations:
        raise ValueError("Tambahkan minimal satu TP.")
    result, seen = [], set()
    for entry in allocations:
        key = entry["hierarchy_key"]
        qty = D(str(entry["quantity"]))
        if key not in candidates or key in seen:
            raise ValueError("TP tidak tersedia atau dipilih lebih dari sekali.")
        if not qty.is_finite() or qty != qty.to_integral_value() or qty * original <= 0:
            raise ValueError(
                "Quantity harus bulat, bukan nol, dan searah quantity asli (termasuk retur)."
            )
        person = int(candidates[key]["MRID"])
        if person in seen:
            raise ValueError("TP yang sama tidak boleh diulang.")
        seen.add(person)
        result.append({"hierarchy_key": key, "quantity": int(qty)})
    if sum(D(r["quantity"]) for r in result) != original:
        raise ValueError("Total quantity semua TP harus sama dengan quantity asli.")
    return result


def split_source_row(source, allocations, candidates, sales_people):
    """Last share receives rounding remainder so every amount stays exact."""
    result = []
    total = D(str(source["quantity"]))
    remaining = {k: D(str(source[k])) for k in AMOUNTS if source.get(k) is not None}
    for index, allocation in enumerate(allocations):
        row = dict(source)
        last = index == len(allocations) - 1
        for field in remaining:
            amount = (
                remaining[field]
                if last
                else (
                    D(str(source[field])) * D(allocation["quantity"]) / total
                ).quantize(D("0.00000001"))
            )
            row[field] = amount
            remaining[field] -= amount
        row["quantity"] = allocation["quantity"]
        hierarchy = candidates[allocation["hierarchy_key"]]
        row.update(TPID=int(hierarchy["MRID"]), TP=hierarchy["MRNAME"].strip())
        for level in ("SPV", "DM", "AM", "RM", "SM", "GSM"):
            for target, origin in [
                (level, level + "NAME"),
                (level + "ID", level + "ID"),
            ]:
                if target in row:
                    row[target] = (
                        hierarchy[origin].strip()
                        if isinstance(hierarchy[origin], str)
                        else hierarchy[origin]
                    )
        if "Sales Person" in row:
            row["Sales Person"] = sales_people.get(int(hierarchy["MRID"]), "BLANK_QL2")
        result.append(row)
    return result


class SalesPanelMixin:
    def read_panel_rows(self, sql):
        """Read typed MySQL report rows in batches."""
        query = self.database.CreateQueryDef("", sql)
        self.bind_query_parameters(query)
        cursor = query.OpenRecordset(4)
        try:
            columns = [f.Name for f in cursor.Fields]
            result = []
            while not cursor.EOF:
                result.extend(
                    dict(zip(columns, row)) for row in zip(*cursor.GetRows(500))
                )
            return result
        finally:
            cursor.Close()
            query.Close()

    def ensure_panel_table(self):
        if not self.shared:
            raise ValueError("Panel memerlukan database bersama.")
        self.shared.connection.cursor().execute(
            """CREATE TABLE IF NOT EXISTS pj_sales_panel (
            line_key CHAR(64) PRIMARY KEY, decision_json LONGTEXT NOT NULL,
            created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
        )

    def prepare_panel_sources(self):
        """Restore pristine typed snapshots on re-export; new runs take new snapshots."""
        from sales_workflow import quote_identifier

        tables = [
            t.Name
            for t in self.database.TableDefs
            if t.Name.startswith("C_REPORT_HARIAN_")
            and "TPID" in {f.Name for f in t.Fields}
        ]
        state = self.get_processing_state()
        token = str(state["run_id"])
        names = {t.Name for t in self.database.TableDefs}
        if "WFPanels" not in names:
            self.database.Execute(
                "CREATE TABLE WFPanels (source_name TEXT(100), base_name TEXT(100), run_token TEXT(100))",
                128,
            )
        for table in tables:
            base = "PANEL_BASE_" + hashlib.sha256(table.encode()).hexdigest()[:16]
            records = self.read_panel_rows(
                "SELECT * FROM WFPanels WHERE source_name='" + table + "'"
            )
            if records and records[0]["run_token"] == token:
                self.database.Execute("DELETE FROM [" + table + "]", 128)
                self.database.Execute(
                    "INSERT INTO [" + table + "] SELECT * FROM [" + base + "]", 128
                )
            else:
                if base in {t.Name for t in self.database.TableDefs}:
                    self.database.TableDefs.Delete(base)
                self.database.Execute(
                    "SELECT * INTO [" + base + "] FROM [" + table + "]", 128
                )
                self.database.Execute(
                    "DELETE FROM WFPanels WHERE source_name='" + table + "'", 128
                )
                self.database.TableDefs.Refresh()
                self.insert_local_record(
                    "WFPanels",
                    {"source_name": table, "base_name": base, "run_token": token},
                )

    def panel_original_rows(self):
        names = {t.Name for t in self.database.TableDefs}
        table = REPORT_TABLE
        if "WFPanels" in names:
            records = self.read_panel_rows(
                "SELECT * FROM WFPanels WHERE source_name='" + REPORT_TABLE + "'"
            )
            if records and records[0]["run_token"] == str(
                self.get_processing_state()["run_id"]
            ):
                table = records[0]["base_name"]
        return identify_original_lines(
            self.read_panel_rows(
                "SELECT * FROM ["
                + table
                + "] WHERE tahun=[pYear] AND bulan=[pMonth] AND nomor_faktur Is Not Null AND quantity<>0"
            )
        )

    def search_panel_sales(self, field="outlet", search=""):
        fields = {
            "outlet": ("outlet", "outid"),
            "invoice": ("nomor_faktur",),
            "tp": ("TP", "TPID"),
        }
        if field not in fields:
            raise ValueError("Pilih pencarian outlet, faktur atau TP.")
        terms = str(search).casefold().split()
        decisions = {r["key"]: r for r in self.load_panel_decisions()}
        result = []
        for row in self.panel_original_rows():
            if all(
                term
                in " ".join(str(row.get(k) or "") for k in fields[field]).casefold()
                for term in terms
            ):
                key = line_key(row)
                result.append(
                    {
                        k: row.get(k)
                        for k in IDENTITY
                        + ("outlet", "product", "quantity", "TP", "TPID")
                    }
                )
                result[-1].update(
                    key=key, allocations=decisions.get(key, {}).get("allocations", [])
                )
        return result

    def load_panel_decisions(self):
        if not self.shared:
            return []
        self.ensure_panel_table()
        return [
            json.loads(r[0])
            for r in self.shared.connection.cursor()
            .execute("SELECT decision_json FROM pj_sales_panel")
            .fetchall()
        ]

    def save_panel_allocations(self, key, allocations, whole_invoice=False):
        """A full-invoice override requires exactly one selected TP."""
        with self.exclusive_processing_lease():
            self.require_completed_report_for_tp_changes()
            originals = self.panel_original_rows()
            source = next((r for r in originals if line_key(r) == key), None)
            if source is None:
                raise ValueError("Baris sumber berubah. Cari kembali.")
            candidates = {
                r["hierarchy_key"]: r for r in self.search_tp_hierarchy_candidates()
            }
            selected = validate_allocations(source["quantity"], allocations, candidates)
            rows = [source]
            if whole_invoice:
                if len(selected) != 1:
                    raise ValueError(
                        "Override satu faktur memerlukan satu TP. Untuk sharing, edit tiap produk."
                    )
                rows = [
                    r
                    for r in originals
                    if all(
                        r.get(k) == source.get(k)
                        for k in KEY_FIELDS + ("nomor_faktur",)
                    )
                ]
            decisions = []
            for row in rows:
                shares = (
                    [
                        {
                            "hierarchy_key": selected[0]["hierarchy_key"],
                            "quantity": int(row["quantity"]),
                        }
                    ]
                    if whole_invoice
                    else selected
                )
                validate_allocations(row["quantity"], shares, candidates)
                decisions.append(
                    {
                        "key": line_key(row),
                        "quantity": str(row["quantity"]),
                        "allocations": shares,
                    }
                )
            self.ensure_panel_table()
            self.ensure_pending_changes_table()
            with self.local_transaction():
                for row, decision in zip(rows, decisions):
                    self.shared.connection.cursor().execute(
                        "INSERT INTO pj_sales_panel (line_key,decision_json) VALUES (?,?) ON DUPLICATE KEY UPDATE decision_json=VALUES(decision_json)",
                        decision["key"],
                        json.dumps(decision),
                    )
                    shares = ", ".join(
                        f"{candidates[part['hierarchy_key']]['MRNAME']} × {part['quantity']}"
                        for part in decision["allocations"]
                    )
                    self.record_pending_change(
                        "PANEL",
                        decision["key"],
                        f"{row['outlet']} · {row['nomor_faktur']} · {row['product']} → {shares}",
                    )
                self.write_workflow_log(
                    "PANEL", str(len(decisions)) + " baris alokasi disimpan"
                )
            return {
                "saved": len(decisions),
                "by_key": {d["key"]: d["allocations"] for d in decisions},
            }

    def apply_panel_allocations(self):
        """Replace original report rows atomically; never append on top of a split."""
        from sales_workflow import (
            normalize_sales_person_name,
            quote_identifier,
            sql_text,
        )

        decisions = {r["key"]: r for r in self.load_panel_decisions()}
        applied = set()
        if not decisions:
            return applied
        candidates = {
            r["hierarchy_key"]: r for r in self.search_tp_hierarchy_candidates()
        }
        people = {
            int(r["TPID"]): normalize_sales_person_name(r["SP"])
            for r in self.read_panel_rows("SELECT TPID,SP FROM C_Sales_Person")
        }
        with self.local_transaction():
            tables = [
                t.Name
                for t in self.database.TableDefs
                if t.Name.startswith("C_REPORT_HARIAN_")
                and "TPID" in {f.Name for f in t.Fields}
            ]
            for table in tables:
                rows = identify_original_lines(
                    self.read_panel_rows("SELECT * FROM [" + table + "]")
                )
                if not any(line_key(r) in decisions for r in rows):
                    continue
                output = []
                for row in rows:
                    decision = decisions.get(line_key(row))
                    if not decision:
                        continue
                    if D(str(row["quantity"])) != D(decision["quantity"]):
                        raise ValueError(
                            "Quantity sumber panel berubah; periksa alokasi kembali."
                        )
                    shares = validate_allocations(
                        row["quantity"], decision["allocations"], candidates
                    )
                    if table == REPORT_TABLE:
                        applied.add(line_key(row))
                    condition = " AND ".join(
                        "["
                        + k
                        + "]"
                        + (
                            " Is Null"
                            if row[k] is None
                            else "="
                            + (
                                sql_text(row[k])
                                if self.database.TableDefs(table).Fields(k).Type
                                in (10, 12)
                                else canonical_identifier(row[k])
                            )
                        )
                        for k in IDENTITY
                    )
                    self.database.Execute(
                        "DELETE FROM [" + table + "] WHERE " + condition, 128
                    )
                    output.extend(split_source_row(row, shares, candidates, people))
                for row in output:
                    # Preserve native float destinations; Decimal fields keep
                    # their declared scale through the typed insert helper.
                    values = {
                        k: (
                            float(v)
                            if isinstance(v, D)
                            and self.database.TableDefs(table).Fields(k).Type in (6, 7)
                            else v
                        )
                        for k, v in row.items()
                        if k != "_panel_key"
                    }
                    self.insert_local_record(table, values)
        return applied
