"""Shared APL branch and product maintenance. SQL identifiers are fixed here."""
import getpass
import json
import socket
from decimal import Decimal, InvalidOperation

from outlet_matching_editor import mapping_version, query_rows

PRODUCT = "pj_d_sales_product"
BRANCH = "pj_d_new_autosales_xmatch_dist"
ERP = "pj_e_distributor"
PRODUCT_FIELDS = ("proid", "nama", "kemasan", "isi", "satuan", "hna", "prgid")
BRANCH_FIELDS = ("COMID", "DISID", "KODE", "NAMA", "KOTA", "DIST_KOTA",
                 "ID_KOTA", "ALAMAT", "CP", "TELP", "AREA", "REGION", "PULAU",
                 "ID_PROV", "URUT_KOTA", "URUT_PROV", "URUT_PROV2")
SPECS = {"products": (PRODUCT, PRODUCT_FIELDS), "branches": (BRANCH, BRANCH_FIELDS)}
IDS = {"proid", "COMID", "DISID", "prgid"}
LIMITS = {"kemasan": 30, "satuan": 15, "PULAU": 45}


def master_rows(cursor, kind, row_id=None):
    table, fields = SPECS[kind]
    columns = ",".join("m.`" + field + "`" for field in fields)
    extra = ""
    where = "1=1"
    if table == BRANCH:
        where = "m.ID_DIST='APL'"
        extra = f""", (SELECT MAX(e.KOTA) FROM {ERP} e WHERE e.DIST_KOTA=m.DIST_KOTA
                  AND e.ID_DIST='APL') AS erp_city"""
        partners = dict(cursor.execute(
            f"SELECT DIST_KOTA,COUNT(*) FROM {BRANCH} GROUP BY DIST_KOTA"
        ).fetchall())
    sql = f"SELECT m._pj_row,m.modified,{columns}{extra} FROM {table} m WHERE {where}"
    args = []
    if row_id is not None:
        sql += " AND m._pj_row=? FOR UPDATE"
        args.append(row_id)
    else:
        sql += " ORDER BY m.nama,m._pj_row"
    rows = query_rows(cursor.execute(sql, *args))
    for row in rows:
        if table == BRANCH:
            row["partners"] = partners.get(row["DIST_KOTA"], 0)
        row["version"] = mapping_version(row)
        for field, value in row.items():
            if isinstance(value, Decimal):
                row[field] = format(value.normalize(), "f")
    return rows


def validate(fields, supplied):
    values = {}
    for key in fields:
        value = str(supplied.get(key) if supplied.get(key) is not None else "").strip()
        if not value:
            if key in ("proid", "nama", "COMID", "DISID", "KODE", "NAMA", "KOTA", "DIST_KOTA"):
                raise ValueError(f"{key} wajib diisi.")
            values[key] = None
            continue
        if key in IDS or key in ("isi", "hna", "REGION", "TELP"):
            try:
                number = Decimal(value)
            except InvalidOperation:
                raise ValueError(f"{key} harus berupa angka.") from None
            if not number.is_finite() or number < 0 or number >= 10**22 or number.as_tuple().exponent < -8:
                raise ValueError(f"Nilai {key} di luar batas.")
            if key in IDS and (number != int(number) or number >= 10**15 or (not number and key != "prgid")):
                raise ValueError(f"Periksa ID {key}.")
            values[key] = number
        else:
            if len(value) > LIMITS.get(key, 255):
                raise ValueError(f"{key} terlalu panjang.")
            values[key] = value
    return values


def check_references(cur, kind, row):
    if kind == "products":
        checks = [
            ("pj_d_new_autosales_xmatch_product", "id=?"),
            ("pj_c_item_code", "proid=?"), ("pj_d_new_autosales_master_group", "proid=?"),
            ("pj_sls_tender", "proid=?"), ("pj_sls_tender_review", "proid=?"),
            ("pj_d_sales_sales_harian", "proid=?"), ("pj_sales_result", "proid=?"),
        ]
        args = (row["proid"],)
    else:
        checks = [(table, "comid=? AND disid=?") for table in (
            "pj_d_sales_matching_outlet", "pj_d_new_autosales_xmatch_product",
            "pj_sales_result", "pj_sls_tender", "pj_sls_tender_review")]
        args = (row["COMID"], row["DISID"])
        if cur.execute("SELECT 1 FROM pj_sales_source WHERE KODE_COMP=? LIMIT 1", row["KODE"]).fetchone():
            raise ValueError("Cabang sudah digunakan dalam data APL.")
    for table, condition in checks:
        if cur.execute(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1", *args).fetchone():
            raise ValueError("Data sudah digunakan dalam transaksi atau pemetaan. Gunakan Edit.")


def write_row(cur, table, values, row_id, delete=False):
    if delete:
        cur.execute(f"DELETE FROM {table} WHERE _pj_row=?", row_id)
    elif row_id is None:
        columns = ",".join(f"`{key}`" for key in values)
        params = ",".join("?" for key in values)
        cur.execute(f"INSERT INTO {table} ({columns}) VALUES ({params})", *values.values())
    else:
        assignments = ",".join(f"`{key}`=?" for key in values)
        cur.execute(f"UPDATE {table} SET {assignments} WHERE _pj_row=?", *values.values(), row_id)


def sync_erp(cur, old, values, city, delete):
    # ERP resolves sales partners by DIST_KOTA. Shared codes must keep their
    # existing city when an individual APL branch is edited or removed.
    code = values["DIST_KOTA"]
    matches = cur.execute(
        f"SELECT _pj_row,KOTA,ID_DIST FROM {ERP} WHERE DIST_KOTA=? FOR UPDATE", code
    ).fetchall()
    if old and old["partners"] > 1:
        if not delete and city != old["erp_city"]:
            raise ValueError("Kota ERP digunakan bersama oleh beberapa cabang.")
        return
    if len(matches) > 1 or (matches and (not old or matches[0][2] != "APL")):
        raise ValueError("Kode mitra sudah digunakan di ERP.")
    if delete and not matches:
        return
    if not delete and (not city or len(city) > 255):
        raise ValueError("Isi kota ERP.")
    # Some ERP contact and address fields are maintained independently.
    # Existing partners only need the city used by the ERP report.
    erp_values = {"KOTA": city} if matches else {**values, "KOTA": city}
    write_row(cur, ERP, erp_values, matches[0][0] if matches else None, delete)


def save_master(engine, data):
    kind, action = data["kind"], data["operation"]
    table, fields = SPECS[kind]
    reason = str(data.get("reason") or "").strip()
    if action not in ("create", "update", "delete") or not reason or len(reason) > 500:
        raise ValueError("Isi alasan perubahan (maksimal 500 karakter).")
    delete = action == "delete"
    row_id = None if action == "create" else int(data["row_id"])
    with engine.exclusive_processing_lease():
        conn = engine.database.raw
        cur = conn.cursor()
        cur.execute("""CREATE TABLE IF NOT EXISTS pj_master_history (
            history_id BIGINT AUTO_INCREMENT PRIMARY KEY, entity VARCHAR(20), event_type VARCHAR(12),
            reference_code VARCHAR(100), before_json LONGTEXT, after_json LONGTEXT,
            reason VARCHAR(500), source_pc VARCHAR(255), source_user VARCHAR(255),
            created DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
            modified DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
        conn.autocommit = False
        try:
            old = None
            if row_id is not None:
                found = master_rows(cur, kind, row_id)
                if not found or found[0]["version"] != data.get("version"):
                    raise ValueError("Data berubah. Muat ulang sebelum menyimpan.")
                old = found[0]
            values = {k: old[k] for k in fields} if delete else validate(fields, data["values"])
            if delete:
                check_references(cur, kind, old)
            if kind == "products":
                reference = str(values["proid"])
                if old and Decimal(old["proid"]) != Decimal(reference):
                    raise ValueError("ID produk tidak dapat diganti.")
                if not old and cur.execute(f"SELECT 1 FROM {PRODUCT} WHERE proid=? FOR UPDATE", reference).fetchone():
                    raise ValueError("ID produk sudah ada.")
            else:
                values["ID_DIST"] = "APL"
                reference = f"{values['COMID']}/{values['DISID']}"
                if old and any(str(values[k]) != str(old[k]) for k in ("COMID","DISID","DIST_KOTA","KODE")):
                    raise ValueError("Identitas cabang tidak dapat diganti.")
                if not old and cur.execute(
                    f"SELECT 1 FROM {BRANCH} WHERE (COMID=? AND DISID=?) OR KODE=? OR DIST_KOTA=? FOR UPDATE",
                    values["COMID"], values["DISID"], values["KODE"], values["DIST_KOTA"]
                ).fetchone():
                    raise ValueError("ID atau kode cabang sudah digunakan.")
                city = str(data.get("values", {}).get("erp_city") or "").strip()
                sync_erp(cur, old, values, city, delete)
            write_row(cur, table, values, row_id, delete)
            if kind == "branches":
                values["erp_city"] = city
            cur.execute("""INSERT INTO pj_master_history
                (entity,event_type,reference_code,before_json,after_json,reason,source_pc,source_user)
                VALUES (?,?,?,?,?,?,?,?)""", kind, action, reference,
                json.dumps(old, default=str, ensure_ascii=False) if old else None,
                None if delete else json.dumps(values, default=str, ensure_ascii=False),
                reason, socket.gethostname(), getpass.getuser())
            conn.commit()
            return {"saved": True}
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.autocommit = True

