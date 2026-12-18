"""Preview and atomically renumber one directory identity across saved periods."""
import json

from salesperson_directory import ROLES, version
from tp_assignment import CHAIN_FIELDS, hierarchy_identity


def change_salesperson_id(engine, data, confirm=False):
    from sales_workflow import exact_identifier

    role = data["role"]
    old, new = (exact_identifier(data[key]) for key in ("person_id", "new_id"))
    reason = str(data.get("reason", "")).strip()
    year, month = int(data["year"]), int(data["month"])
    if role not in ROLES or not old or not new or old == new:
        raise ValueError("Pilih jabatan dan dua ID positif yang berbeda.")
    if not reason or len(reason) > 500:
        raise ValueError("Isi alasan perubahan (maksimum 500 karakter).")

    with engine.exclusive_processing_lease():
        engine.ensure_salesperson_directory()
        engine.ensure_shared_tp_assignment_table()
        engine.ensure_direct_outlet_tp_table()
        engine.ensure_panel_table()
        conn = engine.shared.connection
        conn.autocommit = False
        try:
            cur = conn.cursor()
            people = dict(cur.execute(
                "SELECT person_id,person_name FROM pj_salesperson_directory "
                "WHERE role=? AND person_id IN (?,?) FOR UPDATE", role, old, new
            ).fetchall())
            if new in people or old not in people:
                raise ValueError("ID baru sudah digunakan atau ID lama tidak tersedia.")
            changes = []
            records = []
            hashes = {}
            periods = []
            for y, m, raw in cur.execute(
                "SELECT tahun,bulan,rows_json FROM pj_sales_structure_periods ORDER BY tahun,bulan FOR UPDATE"
            ).fetchall():
                rows = json.loads(raw)
                affected = []
                for row in rows:
                    current = exact_identifier(row.get(role+"ID") or 0)
                    if current == new:
                        raise ValueError(f"ID baru sudah ada pada struktur {m}/{y}.")
                    if current != old:
                        continue
                    # The application hashes typed IDs as read back from MySQL.
                    chain = {k: (exact_identifier(row[k]) if k.endswith("ID") and row[k] is not None
                                 else row[k]) for k in CHAIN_FIELDS}
                    previous = hierarchy_identity(chain)
                    chain[role+"ID"] = new
                    hashes[previous] = hierarchy_identity(chain)
                    affected.append(f"TP {row['MRNAME']} ({exact_identifier(row['MRID'])})")
                    row[role+"ID"] = new
                if affected:
                    periods.append(f"{y}-{m:02d}")
                    records.extend(f"Struktur {y}-{m:02d} / {tp}" for tp in affected)
                    changes.append(("UPDATE pj_sales_structure_periods SET rows_json=? WHERE tahun=? AND bulan=?",
                                    (json.dumps(rows, ensure_ascii=False), y, m)))
            if role == "MR":
                for company, outlet, division, tp in cur.execute(
                    "SELECT comid,outid,division,tpid FROM pj_outlet_tp WHERE tpid IN (?,?) "
                    "ORDER BY comid,outid,division FOR UPDATE", old, new
                ).fetchall():
                    if tp == new:
                        raise ValueError("ID baru sudah dipakai pada penugasan outlet.")
                    records.append(f"Outlet {outlet} / perusahaan {company} / {division}")
                    changes.append(("UPDATE pj_outlet_tp SET tpid=? WHERE comid=? AND outid=? AND division=?",
                                    (new, company, outlet, division)))
            for key, identity, tp, h in cur.execute(
                "SELECT assignment_key,identity_json,tpid,hierarchy_key FROM pj_tp_assignments ORDER BY assignment_key FOR UPDATE"
            ).fetchall():
                if role == "MR" and (tp == new or (tp == old and h not in hashes)):
                    raise ValueError("Konflik pada Outlet Blanks. Periksa penugasan TP terlebih dahulu.")
                if h in hashes:
                    info = json.loads(identity)
                    records.append(f"Outlet Blanks {info['bulan']}/{info['tahun']} / outlet {info['outid']} / TP {tp}")
                    changes.append(("UPDATE pj_tp_assignments SET tpid=?,hierarchy_key=? WHERE assignment_key=?",
                                    (new if role == "MR" else tp, hashes[h], key)))
            for key, raw in cur.execute(
                "SELECT line_key,decision_json FROM pj_sales_panel ORDER BY line_key FOR UPDATE"
            ).fetchall():
                decision = json.loads(raw)
                changed = False
                for share in decision["allocations"]:
                    h = share["hierarchy_key"]
                    if h in hashes:
                        share["hierarchy_key"] = hashes[h]
                        changed = True
                if changed:
                    records.append(f"Panel / {key} / qty {decision['quantity']}")
                    changes.append(("UPDATE pj_sales_panel SET decision_json=? WHERE line_key=?",
                                    (json.dumps(decision), key)))
            preview = {"role": role, "old": old, "new": new, "name": people[old],
                       "records": records, "periods": periods}
            signature = version([preview, changes, year, month, reason])
            if not confirm:
                conn.rollback()
                return {**preview, "version": signature}
            if signature != data.get("version"):
                raise ValueError("Data berubah. Tampilkan pratinjau baru sebelum mengonfirmasi.")
            cur.execute("UPDATE pj_salesperson_directory SET person_id=? WHERE role=? AND person_id=?", new, role, old)
            for sql, args in changes:
                cur.execute(sql, *args)
            engine.record_salesperson_history("ID_CHANGE", year, month, role, new,
                {"person_id": old, "name": people[old]}, preview, reason)
            conn.commit()
            engine._active_structure_signature = None
            return {"saved": True, "periods": periods}
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.autocommit = True
