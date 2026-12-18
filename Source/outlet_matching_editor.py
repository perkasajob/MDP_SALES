"""Correct existing shared outlet mappings, with optimistic locking and audit."""

import hashlib
import json
import socket


def mapping_version(row):
    return hashlib.sha256(
        json.dumps(row, sort_keys=True, default=str).encode()
    ).hexdigest()


def query_rows(cursor):
    fields = [column[0] for column in cursor.description]
    return [dict(zip(fields, row)) for row in cursor.fetchall()]


def search_pattern(text):
    return (
        "%"
        + str(text or "")
        .strip()[:150]
        .replace("!", "!!")
        .replace("%", "!%")
        .replace("_", "!_")
        + "%"
    )


def outlet_search_filter(search, columns):
    """Each word may occur in a different field, in any order."""
    terms = str(search or "")[:200].split()
    if not terms:
        return "1=1", []
    # Columns are fixed expressions provided by the caller. Only values
    # entered by users are bound as parameters, including literal % and _.
    clause = " OR ".join(f"LOWER({column}) LIKE LOWER(?) ESCAPE '!'" for column in columns)
    where = " AND ".join(f"({clause})" for term in terms)
    return where, [search_pattern(term) for term in terms for column in columns]


class OutletMatchingEditorMixin:
    def ensure_outlet_editor_indexes(self):
        """Non-unique indexes speed joins without rejecting historical records."""
        if getattr(self, "_outlet_editor_indexes_ready", False):
            return
        cursor = self.shared.connection.cursor()
        indexes = (
            ("pj_d_sales_matching_outlet", "pj_outlet_map_key", "comid,disid,kode"),
            ("pj_d_sales_matching_outlet", "pj_outlet_map_destination", "comid,id"),
            ("pj_d_sales_outlet", "pj_outlet_master_key", "comid,outid"),
        )
        for table, name, columns in indexes:
            if not cursor.execute(
                "SELECT 1 FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND INDEX_NAME=? LIMIT 1",
                table,
                name,
            ).fetchone():
                try:
                    cursor.execute(
                        "CREATE INDEX " + name + " ON " + table + " (" + columns + ")"
                    )
                except Exception as error:
                    if "Duplicate key name" not in str(error):
                        raise
        self._outlet_editor_indexes_ready = True

    def matching_editor_companies(self):
        self.ensure_outlet_editor_indexes()
        return query_rows(
            self.shared.connection.cursor().execute(
                "SELECT comid,nama_comid FROM pj_d_sales_communication_points WHERE comid>0 ORDER BY nama_comid"
            )
        )

    def search_existing_outlet_mappings(self, search="", company=None):
        """Search saved mappings directly in the shared store, not a stale cache."""
        from sales_workflow import exact_identifier

        self.ensure_outlet_editor_indexes()
        condition = ""
        match, params = outlet_search_filter(
            search, ("m.kode", "m.nama", "m.keterangan", "o.nama", "o.alamat_ktr")
        )
        if company not in (None, ""):
            condition = " AND m.comid=?"
            params.append(exact_identifier(company))
        cursor = self.shared.connection.cursor().execute(
            """SELECT m.*,o.nama AS current_name,o.alamat_ktr AS current_address
            FROM pj_d_sales_matching_outlet m LEFT JOIN pj_d_sales_outlet o
            ON m.comid=o.comid AND m.id=o.outid
            WHERE """
            + match
            + condition
            + " ORDER BY m.nama,m.comid,m.disid,m.kode LIMIT 101",
            *params,
        )
        rows = query_rows(cursor)
        # The version is calculated from the mapping alone, excluding the join.
        for row in rows:
            original = {
                key: value
                for key, value in row.items()
                if key not in ("current_name", "current_address")
            }
            row["version"] = mapping_version(original)
        return {"rows": rows[:100], "more": len(rows) > 100}

    def search_replacement_outlets(self, company, search=""):
        from sales_workflow import exact_identifier

        self.ensure_outlet_editor_indexes()
        company = exact_identifier(company)
        match, params = outlet_search_filter(
            search, ("nama", "alamat_ktr", "CAST(outid AS CHAR)")
        )
        cursor = self.shared.connection.cursor().execute(
            f"""SELECT comid,outid,nama,alamat_ktr,kodepos,kabupaten
            FROM pj_d_sales_outlet WHERE comid=? AND {match}
            ORDER BY nama,outid LIMIT 101""",
            company, *params,
        )
        rows = query_rows(cursor)
        return {"rows": rows[:100], "more": len(rows) > 100}

    def ensure_outlet_matching_audit(self):
        self.shared.connection.cursor().execute(
            """CREATE TABLE IF NOT EXISTS pj_outlet_matching_audit (
            audit_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            mapping_row BIGINT NOT NULL,comid BIGINT NOT NULL,disid BIGINT NOT NULL,
            distributor_code VARCHAR(255) NOT NULL,old_outid BIGINT,new_outid BIGINT NOT NULL,
            reason VARCHAR(500) NOT NULL,before_json LONGTEXT NOT NULL,after_json LONGTEXT NOT NULL,
            source_pc VARCHAR(255) NOT NULL,
            created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
            INDEX pj_outlet_audit_key(comid,disid,distributor_code)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
        )

    def correct_saved_outlet_mapping(
        self, mapping_row, expected_version, new_outid, reason
    ):
        """Change the authoritative mapping + audit in one server transaction.

        The old outlet master is retained. The mapping's source code/name stay
        intact; only its destination id changes. A stale browser must reload.
        """
        from sales_workflow import exact_identifier, sql_text

        mapping_row, new_outid = map(exact_identifier, (mapping_row, new_outid))
        if not new_outid:
            raise ValueError("Pilih outlet tujuan dengan ID yang valid.")
        reason = str(reason or "").strip()
        if not reason or len(reason) > 500:
            raise ValueError("Isi alasan perubahan (maksimum 500 karakter).")
        with self.exclusive_processing_lease():
            self.ensure_outlet_matching_audit()
            connection = self.shared.connection
            connection.autocommit = False
            try:
                cursor = connection.cursor()
                found = query_rows(
                    cursor.execute(
                        "SELECT * FROM pj_d_sales_matching_outlet WHERE _pj_row=? FOR UPDATE",
                        mapping_row,
                    )
                )
                if len(found) != 1:
                    raise ValueError("Mapping tidak ditemukan. Cari ulang.")
                before = found[0]
                if mapping_version(before) != expected_version:
                    raise ValueError(
                        "Mapping sudah berubah di PC lain. Cari ulang sebelum menyimpan."
                    )
                company = exact_identifier(before["comid"])
                distributor = exact_identifier(before["disid"])
                code = before["kode"]
                if not company or not distributor:
                    raise ValueError(
                        "Mapping ini tidak memiliki perusahaan/distributor yang valid."
                    )
                same = cursor.execute(
                    "SELECT COUNT(*) FROM pj_d_sales_matching_outlet WHERE comid=? AND disid=? AND kode=?",
                    company,
                    distributor,
                    code,
                ).fetchone()[0]
                if same != 1:
                    raise ValueError(
                        "Kode distributor memiliki mapping ganda. Perlu diperiksa sebelum diedit."
                    )
                if int(before["id"] or 0) == new_outid:
                    raise ValueError("Pilih outlet pengganti yang berbeda.")
                valid = cursor.execute(
                    "SELECT COUNT(*) FROM pj_d_sales_outlet WHERE comid=? AND outid=?",
                    company,
                    new_outid,
                ).fetchone()[0]
                if valid != 1:
                    raise ValueError(
                        "Outlet tujuan tidak tersedia atau bukan milik perusahaan ini."
                    )
                cursor.execute(
                    "UPDATE pj_d_sales_matching_outlet SET id=? WHERE _pj_row=?",
                    new_outid,
                    mapping_row,
                )
                after = query_rows(
                    cursor.execute(
                        "SELECT * FROM pj_d_sales_matching_outlet WHERE _pj_row=?",
                        mapping_row,
                    )
                )[0]
                cursor.execute(
                    """INSERT INTO pj_outlet_matching_audit
                    (mapping_row,comid,disid,distributor_code,old_outid,new_outid,reason,before_json,after_json,source_pc)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    mapping_row,
                    company,
                    distributor,
                    code,
                    before["id"],
                    new_outid,
                    reason,
                    json.dumps(before, default=str),
                    json.dumps(after, default=str),
                    socket.gethostname(),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.autocommit = True
            # Shared data is authoritative. Local caches are refreshed on the
            # next full run; update existing cache rows for this open session.
            condition = f"comid={company} AND disid={distributor} AND kode=" + sql_text(
                code
            )
            warning = None
            try:
                with self.local_transaction():
                    for table in ("D_sales_matching_outlet",):
                        self.database.Execute(
                            "UPDATE ["
                            + table
                            + "] SET id="
                            + str(new_outid)
                            + " WHERE "
                            + condition,
                            128,
                        )
            except Exception:
                warning = "Mapping bersama tersimpan; cache lokal akan diperbarui saat proses penuh dijalankan."
            return {
                "saved": True,
                "warning": warning,
                "message": "Mapping bersama tersimpan. Jalankan seluruh proses untuk bulan yang terdampak; Buat ulang laporan saja tidak memperbaiki outlet pada transaksi lama.",
            }
