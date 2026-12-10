"""Validate original APL Customer Details CSV and refresh matched outlet details.

Distributor codes select existing APL mappings. No outlet ID, mapping,
TP assignment or sales value is changed. Unmapped profiles remain available
for a later upload/match. Repeated SA Groups and duplicate channel headings
are retained explicitly, alongside every original source row.
"""

import collections, csv, hashlib, io, json, pathlib, re, uuid, socket, getpass

HEADERS = (
    "Customer - SDS Sold To Customer Code",
    "Customer - Sold To Customer Code",
    "Sold To Customer Name",
    "Customer - Sold To Customer Name2",
    "Customer SA Group",
    "Channel - Customer Local Group 1 Desc",
    "Channel - Customer Local Group 1 Desc",
    "Location - Sold To Customer Address 1",
    "Location - Sold To Customer Address 2",
    "Location - Sold To Post Code",
    "Sold To City",
    "Sold To District",
)
CORE = {
    "name": 2,
    "name2": 3,
    "address1": 7,
    "address2": 8,
    "postcode": 9,
    "city": 10,
    "district": 11,
}


def normalize_code(code):
    code = str(code).strip()
    return str(int(code)) if code.isdigit() else code


def parse_customer_details(content):
    if len(content) > 20 * 1024 * 1024:
        raise ValueError("Maksimum file 20 MB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        headers = tuple(" ".join(x.split()) for x in next(reader))
    except StopIteration:
        raise ValueError("CSV kosong.")
    if headers != HEADERS:
        raise ValueError(
            "Header Customer Details tidak sesuai. Gunakan ekspor asli lengkap; kedua kolom Channel harus tetap ada."
        )
    groups = collections.defaultdict(list)
    total = 0
    for raw in reader:
        if not any(x.strip() for x in raw):
            continue
        if len(raw) != len(HEADERS):
            raise ValueError(
                "Jumlah kolom tidak sesuai pada baris " + str(reader.line_num)
            )
        row = [x.strip() for x in raw]
        code = normalize_code(row[1])
        if not code or not row[2]:
            raise ValueError(
                "Kode/nama customer kosong pada baris " + str(reader.line_num)
            )
        if len(code) > 100:
            raise ValueError("Kode customer terlalu panjang.")
        groups[code].append(row)
        total += 1
    if not total:
        raise ValueError("Tidak ada customer dalam file.")
    records = []
    for code, raws in groups.items():
        item = {"customer_code": code, "source_rows": raws, "field_conflicts": {}}
        for key, index in CORE.items():
            values = {row[index] for row in raws if row[index]}
            if len(values) > 1:
                item["field_conflicts"][key] = sorted(values)
                item[key] = ""  # Ambiguous source data is retained, never guessed.
            else:
                item[key] = next(iter(values), "")
        item["sa_groups"] = sorted({row[4] for row in raws if row[4]})
        item["channels"] = sorted({row[i] for row in raws for i in (5, 6) if row[i]})
        item["sds_codes"] = sorted({row[0] for row in raws if row[0]})
        records.append(item)
    return records, {
        "rows": total,
        "customers": len(records),
        "duplicate_rows_preserved": total - len(records),
        "sha256": hashlib.sha256(content).hexdigest(),
        "ambiguous_customers": sum(bool(x["field_conflicts"]) for x in records),
        "ambiguous_fields": sum(len(x["field_conflicts"]) for x in records),
        "conflict_details": [
            {
                "customer_code": x["customer_code"],
                "name": x["name"],
                "fields": x["field_conflicts"],
            }
            for x in records
            if x["field_conflicts"]
        ],
    }


def ensure_tables(store):
    c = store.connection.cursor()
    c.execute(
        """CREATE TABLE IF NOT EXISTS pj_apl_customer_details (
 customer_code VARCHAR(100) PRIMARY KEY,details_json LONGTEXT NOT NULL,source_sha256 CHAR(64) NOT NULL,
 created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS pj_customer_detail_imports (
 import_id CHAR(32) PRIMARY KEY,filename VARCHAR(255) NOT NULL,source_sha256 CHAR(64) NOT NULL,summary_json LONGTEXT NOT NULL,
 created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS pj_customer_detail_history (
 history_id BIGINT AUTO_INCREMENT PRIMARY KEY,import_id CHAR(32) NOT NULL,comid BIGINT NOT NULL,outid BIGINT NOT NULL,
 before_json LONGTEXT NOT NULL,after_json LONGTEXT NOT NULL,
 created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
    )

    # Older installations may already have the import journal without uploader metadata.
    fields = {
        row[0]
        for row in c.execute("SHOW COLUMNS FROM pj_customer_detail_imports").fetchall()
    }
    for field in ("source_pc", "source_user"):
        if field not in fields:
            c.execute(
                "ALTER TABLE pj_customer_detail_imports ADD COLUMN "
                + field
                + " VARCHAR(255) NOT NULL DEFAULT ''"
            )


def rows(cursor):
    names = [x[0] for x in cursor.description]
    return [dict(zip(names, x)) for x in cursor.fetchall()]


def build_enrichment_plan(store, records):
    mappings = rows(
        store.connection.cursor().execute(
            """SELECT DISTINCT m.comid,m.id,m.kode FROM pj_d_sales_matching_outlet m
 INNER JOIN pj_d_new_autosales_xmatch_dist d ON m.comid=d.COMID AND m.disid=d.DISID
 WHERE UPPER(TRIM(d.ID_DIST))='APL' AND m.id>0 AND m.comid>0 AND m.disid>0"""
        )
    )
    codes = collections.defaultdict(set)
    for record in mappings:
        codes[normalize_code(record["kode"])].add(
            (int(record["comid"]), int(record["id"]))
        )
    proposals = collections.defaultdict(lambda: collections.defaultdict(set))
    blocked = collections.defaultdict(set)
    unmatched = []
    oversize = []
    for record in records:
        matches = codes.get(record["customer_code"], set())
        if not matches:
            unmatched.append(record["customer_code"])
        district = record["district"].split("+", 1)
        values = {
            "nama": record["name"],
            "alamat_ktr": " ".join(
                x for x in (record["address1"], record["address2"]) if x
            ),
            "kodepos": record["postcode"],
            "kabupaten": record["city"],
            "kecamatan": district[0],
            "kelurahan": district[1] if len(district) > 1 else "",
        }
        if any(
            key in record.get("field_conflicts", {}) for key in ("address1", "address2")
        ):
            values["alamat_ktr"] = ""
        limits = {
            "nama": 250,
            "alamat_ktr": 250,
            "kodepos": 20,
            "kabupaten": 255,
            "kecamatan": 100,
            "kelurahan": 100,
        }
        for key in matches:
            ambiguous = record.get("field_conflicts", {})
            if "name" in ambiguous:
                blocked[key].add("nama")
            if "address1" in ambiguous or "address2" in ambiguous:
                blocked[key].add("alamat_ktr")
            if "postcode" in ambiguous:
                blocked[key].add("kodepos")
            if "city" in ambiguous:
                blocked[key].add("kabupaten")
            if "district" in ambiguous:
                blocked[key].update(("kecamatan", "kelurahan"))
            for field, value in values.items():
                if not value:
                    continue
                if len(value) > limits[field]:
                    oversize.append(
                        {"customer_code": record["customer_code"], "field": field}
                    )
                    continue
                proposals[key][field].add(value)
    updates = []
    conflicts = 0
    for (company, outlet), fields in proposals.items():
        found = rows(
            store.connection.cursor().execute(
                "SELECT * FROM pj_d_sales_outlet WHERE comid=? AND outid=?",
                company,
                outlet,
            )
        )
        if len(found) != 1:
            conflicts += 1
            continue
        before = found[0]
        changes = {}
        for field, values in fields.items():
            if field in blocked[(company, outlet)]:
                conflicts += 1
                continue
            if len(values) != 1:
                conflicts += 1
                continue
            value = next(iter(values))
            old = str(before.get(field) or "").strip()
            # Latest clear, non-empty source values replace existing master details.
            # Empty or ambiguous fields never erase known information.
            if old != value:
                changes[field] = value
        if changes:
            updates.append(
                {
                    "comid": company,
                    "outid": outlet,
                    "before": before,
                    "changes": changes,
                }
            )
    return updates, {
        "import_mode": "replace_nonempty_details",
        "matched_customers": len(records) - len(unmatched),
        "unmatched_customers": len(unmatched),
        "unmatched_codes": unmatched,
        "outlets_to_enrich": len(updates),
        "preserved_or_conflicting_fields": conflicts,
        "oversized_fields_preserved_separately": len(oversize),
    }


def stage_customer_details(workflow, filename, content):
    if not str(filename).lower().endswith(".csv"):
        raise ValueError("Pilih file .csv.")
    records, summary = parse_customer_details(content)
    with workflow.exclusive_processing_lease():
        updates, analysis = build_enrichment_plan(workflow.shared, records)
    identifier = uuid.uuid4().hex
    folder = workflow.path.parent / "Imports"
    folder.mkdir(exist_ok=True)
    (folder / (identifier + ".customers.csv")).write_bytes(content)
    (folder / (identifier + ".customers.json")).write_text(
        json.dumps({"filename": pathlib.PureWindowsPath(filename).name}),
        encoding="utf-8",
    )
    return {
        **summary,
        **analysis,
        "upload_id": identifier,
        "filename": pathlib.PureWindowsPath(filename).name,
    }


def publish_customer_details(workflow, upload_id):
    if not re.fullmatch("[0-9a-f]{32}", str(upload_id)):
        raise ValueError("ID upload tidak valid.")
    folder = workflow.path.parent / "Imports"
    records, summary = parse_customer_details(
        (folder / (upload_id + ".customers.csv")).read_bytes()
    )
    filename = json.loads(
        (folder / (upload_id + ".customers.json")).read_text(encoding="utf-8")
    )["filename"]
    store = workflow.shared
    with workflow.exclusive_processing_lease():
        ensure_tables(store)
        prior = (
            store.connection.cursor()
            .execute(
                "SELECT source_sha256,summary_json FROM pj_customer_detail_imports WHERE import_id=?",
                upload_id,
            )
            .fetchone()
        )
        if prior:
            if prior[0] != summary["sha256"]:
                raise ValueError("File upload berubah setelah diimpor.")
            return {**json.loads(prior[1]), "already_imported": True}
        connection = store.connection
        connection.autocommit = False
        try:
            updates, analysis = build_enrichment_plan(store, records)
            cursor = connection.cursor()
            for record in records:
                existing = cursor.execute(
                    "SELECT details_json FROM pj_apl_customer_details WHERE customer_code=? FOR UPDATE",
                    record["customer_code"],
                ).fetchone()
                merged = json.loads(existing[0]) if existing else {}
                merged.update(
                    {
                        key: value
                        for key, value in record.items()
                        if value or key in ("source_rows", "field_conflicts")
                    }
                )
                cursor.execute(
                    "INSERT INTO pj_apl_customer_details (customer_code,details_json,source_sha256) VALUES (?,?,?) ON DUPLICATE KEY UPDATE details_json=VALUES(details_json),source_sha256=VALUES(source_sha256)",
                    record["customer_code"],
                    json.dumps(merged, ensure_ascii=False),
                    summary["sha256"],
                )
            for update in updates:
                fields = update["changes"]
                company, outlet = update["comid"], update["outid"]
                cursor.execute(
                    "UPDATE pj_d_sales_outlet SET "
                    + ",".join("`" + field + "`=?" for field in fields)
                    + " WHERE comid=? AND outid=?",
                    *fields.values(),
                    company,
                    outlet
                )
                after = rows(
                    cursor.execute(
                        "SELECT * FROM pj_d_sales_outlet WHERE comid=? AND outid=?",
                        company,
                        outlet,
                    )
                )[0]
                cursor.execute(
                    "INSERT INTO pj_customer_detail_history (import_id,comid,outid,before_json,after_json) VALUES (?,?,?,?,?)",
                    upload_id,
                    company,
                    outlet,
                    json.dumps(update["before"], default=str),
                    json.dumps(after, default=str),
                )
            result = {**summary, **analysis, "filename": filename}
            cursor.execute(
                "INSERT INTO pj_customer_detail_imports (import_id,filename,source_sha256,summary_json,source_pc,source_user) VALUES (?,?,?,?,?,?)",
                upload_id,
                filename,
                summary["sha256"],
                json.dumps(result),
                socket.gethostname(),
                getpass.getuser(),
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.autocommit = True
    return result


def details_for_new_outlet(workflow, company, distributor, code):
    """Use a saved APL profile when a later manual action creates its outlet."""
    if not workflow.shared:
        return {}
    c = workflow.shared.connection.cursor()
    if not c.execute(
        "SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA='pj_sales_quantum' AND TABLE_NAME='pj_apl_customer_details'"
    ).fetchone():
        return {}
    if not c.execute(
        "SELECT 1 FROM pj_d_new_autosales_xmatch_dist WHERE COMID=? AND DISID=? AND UPPER(TRIM(ID_DIST))='APL' LIMIT 1",
        company,
        distributor,
    ).fetchone():
        return {}
    found = c.execute(
        "SELECT details_json FROM pj_apl_customer_details WHERE customer_code=?",
        normalize_code(code),
    ).fetchone()
    if not found:
        return {}
    record = json.loads(found[0])
    district = str(record.get("district") or "").split("+", 1)
    values = {
        "nama": record.get("name"),
        "alamat_ktr": " ".join(
            x for x in (record.get("address1"), record.get("address2")) if x
        ),
        "kodepos": record.get("postcode"),
        "kabupaten": record.get("city"),
        "kecamatan": district[0],
        "kelurahan": district[1] if len(district) > 1 else "",
    }
    if any(
        key in record.get("field_conflicts", {}) for key in ("address1", "address2")
    ):
        values["alamat_ktr"] = ""
    for source_field, targets in {
        "name": ("nama",),
        "postcode": ("kodepos",),
        "city": ("kabupaten",),
        "district": ("kecamatan", "kelurahan"),
    }.items():
        if source_field in record.get("field_conflicts", {}):
            for target in targets:
                values[target] = ""
    limits = {
        "nama": 250,
        "alamat_ktr": 250,
        "kodepos": 20,
        "kabupaten": 250,
        "kecamatan": 100,
        "kelurahan": 100,
    }
    return {
        key: value
        for key, value in values.items()
        if value and len(value) <= limits[key]
    }
