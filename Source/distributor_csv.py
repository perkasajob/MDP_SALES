"""Parse the original APL CSV before any shared data is changed.

csv.reader handles quoted multiline headings, commas in values and addresses.
Identifiers remain strings. Numeric customer/group codes are normalized to the
legacy APL matching convention (0000264616 -> 264616). Batch duplicates remain.
"""

import csv
import datetime as dt
import decimal
import hashlib
import io
import json
import pathlib
import re
import uuid

D = decimal.Decimal
HEADER_MAP = {
    "Plant": "KODE_COMP",
    "Billing Date": "TANGGAL",
    "Invoice No": "NO_FAKTUR",
    "Material Code": "KODE_PROD",
    "Material Desc": "NAMA_PROD",
    "Batch No": "NO_BATCH",
    "Sold To Customer Code": "KODE_LANG",
    "Sold To Customer Name (EN)": "NAMA_LANG",
    "Sold To Customer Address1": "ALAMAT_LAN",
    "Customer PO No": "SPARE1",
    "Customer SA Group": "kode_pos",
    "Qty - Transaction": "QUANTUM",
    "Value - Transaction": "VALUE_ASLI",
    "ID Net Value Principal - Transaction": "VALUE_NETT",
}
NUMBERS = ("QUANTUM", "VALUE_ASLI", "VALUE_NETT")


def parse_number(value):
    value = value.strip()
    if not re.fullmatch(
        r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", value
    ):
        raise ValueError("Angka tidak valid: " + value)
    result = D(value.replace(",", ""))
    if not result.is_finite():
        raise ValueError("Angka harus terbatas.")
    return result


def parse_distributor_csv(content):
    if len(content) > 20 * 1024 * 1024:
        raise ValueError("File CSV maksimum 20 MB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        raw_headers = next(reader)
    except StopIteration:
        raise ValueError("CSV kosong.")
    headers = [" ".join(h.split()) for h in raw_headers]
    if len(set(headers)) != len(headers):
        raise ValueError("Header CSV duplikat.")
    missing = set(HEADER_MAP) - set(headers)
    if missing:
        raise ValueError("Header wajib tidak ditemukan: " + ", ".join(sorted(missing)))
    indexes = {target: headers.index(source) for source, target in HEADER_MAP.items()}
    records = []
    totals = None
    sums = {key: D(0) for key in NUMBERS}
    for raw in reader:
        if not any(cell.strip() for cell in raw):
            continue
        if len(raw) != len(headers):
            raise ValueError(
                "Jumlah kolom tidak sesuai pada baris CSV " + str(reader.line_num)
            )
        # A footer has no identifiers and contains only summary numeric fields.
        if all(
            not raw[indexes[k]].strip()
            for k in ("KODE_COMP", "TANGGAL", "NO_FAKTUR", "KODE_PROD")
        ):
            if totals is not None:
                raise ValueError("Lebih dari satu baris total.")
            if any(
                raw[indexes[k]].strip() for k in HEADER_MAP.values() if k not in NUMBERS
            ):
                raise ValueError("Baris kosong memiliki data yang tidak dikenal.")
            totals = {key: parse_number(raw[indexes[key]]) for key in NUMBERS}
            continue
        if totals is not None:
            raise ValueError("Data ditemukan setelah baris total.")
        row = {key: raw[index].strip() for key, index in indexes.items()}
        for key in ("KODE_COMP", "TANGGAL", "NO_FAKTUR", "KODE_PROD", "KODE_LANG"):
            if not row[key]:
                raise ValueError(
                    "Kolom " + key + " kosong pada baris " + str(reader.line_num)
                )
        try:
            row["TANGGAL"] = dt.date.fromisoformat(row["TANGGAL"])
        except ValueError:
            raise ValueError(
                "Billing Date harus yyyy-mm-dd pada baris " + str(reader.line_num)
            )
        for key in NUMBERS:
            row[key] = parse_number(row[key])
            sums[key] += row[key]
        if row["QUANTUM"] != row["QUANTUM"].to_integral_value():
            raise ValueError("Quantity harus bilangan bulat.")
        for key in ("KODE_LANG", "kode_pos"):
            if row[key].isdigit():
                row[key] = str(int(row[key]))
        for key, value in row.items():
            if isinstance(value, str) and len(value) > 255:
                raise ValueError("Nilai melebihi 255 karakter: " + key)
        records.append(row)
    if not records:
        raise ValueError("Tidak ada data faktur.")
    if totals is None:
        raise ValueError("Baris total akhir tidak ditemukan; ekspor ulang CSV lengkap.")
    for key in NUMBERS:
        if abs(sums[key] - totals[key]) > D("0.005"):
            raise ValueError(
                "Total "
                + key
                + " berbeda: data "
                + str(sums[key])
                + ", footer "
                + str(totals[key])
            )
    periods = sorted({(x["TANGGAL"].year, x["TANGGAL"].month) for x in records})
    return records, {
        "rows": len(records),
        "latest_billing_date": max(row["TANGGAL"] for row in records).isoformat(),
        "periods": [f"{y}-{m:02d}" for y, m in periods],
        "totals": {k: str(v) for k, v in sums.items()},
        "sha256": hashlib.sha256(content).hexdigest(),
        "headers": list(HEADER_MAP),
    }


def stage_distributor_upload(folder, filename, content):
    if not str(filename).lower().endswith(".csv"):
        raise ValueError("Pilih file .csv.")
    records, summary = parse_distributor_csv(content)
    upload_id = uuid.uuid4().hex
    target = pathlib.Path(folder) / "Imports"
    target.mkdir(exist_ok=True)
    (target / (upload_id + ".csv")).write_bytes(content)
    (target / (upload_id + ".json")).write_text(
        json.dumps({"original_filename": pathlib.PureWindowsPath(filename).name}),
        encoding="utf-8",
    )
    return {
        **summary,
        "upload_id": upload_id,
        "filename": pathlib.PureWindowsPath(filename).name,
    }


def publish_distributor_upload(workflow, upload_id):
    """Revalidate the file, then replace only represented months atomically."""
    if not re.fullmatch("[0-9a-f]{32}", str(upload_id)):
        raise ValueError("ID upload tidak valid.")
    path = workflow.path.parent / "Imports" / (upload_id + ".csv")
    records, summary = parse_distributor_csv(path.read_bytes())
    store = workflow.shared
    if not store:
        raise ValueError("Database bersama belum dikonfigurasi.")
    from shared_store import mysql_identifier

    columns = store.manifest["A_APL"]["columns"]
    if set(columns) != set(HEADER_MAP.values()):
        raise ValueError("Skema APL berubah; impor dibatalkan.")
    with workflow.exclusive_processing_lease():
        connection = store.connection
        connection.autocommit = False
        try:
            cursor = connection.cursor()
            for period in summary["periods"]:
                start = dt.date.fromisoformat(period + "-01")
                end = (start + dt.timedelta(days=32)).replace(day=1)
                cursor.execute(
                    "DELETE FROM "
                    + store.guarded_table("A_APL")
                    + " WHERE TANGGAL>=? AND TANGGAL<?",
                    start,
                    end,
                )
            for offset in range(0, len(records), 100):
                batch = records[offset : offset + 100]
                sql = (
                    "INSERT INTO "
                    + store.guarded_table("A_APL")
                    + " ("
                    + ",".join(map(mysql_identifier, columns))
                    + ") VALUES "
                    + ",".join(
                        "(" + ",".join("?" for _ in columns) + ")" for row in batch
                    )
                )
                cursor.execute(sql, *[row[col] for row in batch for col in columns])
            cursor.execute(
                "INSERT INTO pj_source_imports (relative_filename,source_sha256,row_count) VALUES (?,?,?)",
                str(path.relative_to(workflow.path.parent)),
                summary["sha256"],
                len(records),
            )
            count = cursor.execute(
                "SELECT COUNT(*) FROM " + store.guarded_table("A_APL")
            ).fetchone()[0]
            cursor.execute(
                "UPDATE pj_table_manifest SET row_count=?,content_sha256=? WHERE local_name='A_APL'",
                count,
                summary["sha256"],
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.autocommit = True
    return summary
