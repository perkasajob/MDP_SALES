"""Role-specific shared salesperson names and auditable monthly structure edits."""

import hashlib
import json
import socket
import getpass

ROLES = ("MR", "SPV", "DM", "AM", "RM", "SM", "GSM")


def version(row):
    return hashlib.sha256(
        json.dumps(row, sort_keys=True, default=str).encode()
    ).hexdigest()


def read_rows(cursor):
    names = [f[0] for f in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


class SalespersonDirectoryMixin:
    def ensure_salesperson_directory(self):
        if getattr(self, "_salesperson_directory_ready", False):
            return
        cursor = self.shared.connection.cursor()
        cursor.execute("""CREATE TABLE IF NOT EXISTS pj_salesperson_directory (
            role VARCHAR(8) NOT NULL,person_id BIGINT NOT NULL,person_name VARCHAR(255) NOT NULL,
            created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
            PRIMARY KEY(role,person_id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
        cursor.execute(
            """CREATE TABLE IF NOT EXISTS pj_salesperson_history (
            history_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,event_type VARCHAR(40) NOT NULL,
            tahun INT,bulan INT,role VARCHAR(8),person_id BIGINT,before_json LONGTEXT,after_json LONGTEXT,
            reason VARCHAR(500) NOT NULL,source_pc VARCHAR(255) NOT NULL,source_user VARCHAR(255) NOT NULL,
            created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
            INDEX pj_structure_history_period(tahun,bulan,history_id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
        )
        from sales_workflow import exact_identifier

        records = cursor.execute(
            "SELECT rows_json FROM pj_sales_structure_periods ORDER BY tahun DESC,bulan DESC"
        ).fetchall()
        for record in records:
            for row in json.loads(record[0]):
                for role in ROLES:
                    identifier, name = (
                        row.get(role + "ID"),
                        str(row.get(role + "NAME") or "").strip(),
                    )
                    if identifier not in (None, "") and name:
                        identifier = exact_identifier(identifier)
                        if identifier:
                            cursor.execute(
                                "INSERT IGNORE INTO pj_salesperson_directory (role,person_id,person_name) VALUES (?,?,?)",
                                role,
                                identifier,
                                name,
                            )
        self._salesperson_directory_ready = True

    def search_salesperson_directory(self, role=None, search=""):
        self.ensure_salesperson_directory()
        if role and role not in ROLES:
            raise ValueError("Jabatan tidak valid.")
        condition = " WHERE role=?" if role else ""
        args = [role] if role else []
        rows = read_rows(
            self.shared.connection.cursor().execute(
                "SELECT * FROM pj_salesperson_directory"
                + condition
                + " ORDER BY role,person_name,person_id",
                *args
            )
        )
        words = str(search).casefold().split()
        result = []
        for row in rows:
            if all(
                word in (row["person_name"] + " " + str(row["person_id"])).casefold()
                for word in words
            ):
                row["version"] = version(row)
                result.append(row)
        return result

    def record_salesperson_history(
        self, event, year, month, role, person_id, before, after, reason
    ):
        self.shared.connection.cursor().execute(
            """INSERT INTO pj_salesperson_history
            (event_type,tahun,bulan,role,person_id,before_json,after_json,reason,source_pc,source_user)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            event,
            int(year),
            int(month),
            role,
            person_id,
            (
                json.dumps(before, default=str, ensure_ascii=False)
                if before is not None
                else None
            ),
            json.dumps(after, default=str, ensure_ascii=False),
            reason,
            socket.gethostname(),
            getpass.getuser(),
        )

    def save_salesperson_name(
        self,
        year,
        month,
        role,
        person_id,
        name,
        expected_version,
        reason,
        apply_month=True,
    ):
        from sales_workflow import exact_identifier

        if role not in ROLES:
            raise ValueError("Jabatan tidak valid.")
        person_id = exact_identifier(person_id)
        name = str(name or "").strip()
        reason = str(reason or "").strip()
        if not person_id or not name or len(name) > 255:
            raise ValueError("ID positif dan nama (maksimum 255 karakter) wajib diisi.")
        if not reason or len(reason) > 500:
            raise ValueError("Alasan perubahan wajib diisi (maksimum 500 karakter).")
        with self.exclusive_processing_lease():
            self.ensure_salesperson_directory()
            if apply_month:
                self.load_monthly_structure(year, month)
            connection = self.shared.connection
            connection.autocommit = False
            try:
                cursor = connection.cursor()
                found = read_rows(
                    cursor.execute(
                        "SELECT * FROM pj_salesperson_directory WHERE role=? AND person_id=? FOR UPDATE",
                        role,
                        person_id,
                    )
                )
                before = found[0] if found else None
                if before and (
                    not expected_version or version(before) != expected_version
                ):
                    raise ValueError(
                        "Nama sudah berubah atau ID sudah terdaftar. Cari dan pilih kembali."
                    )
                if not before and expected_version:
                    raise ValueError("Salesperson tidak ditemukan lagi. Cari ulang.")
                if before:
                    cursor.execute(
                        "UPDATE pj_salesperson_directory SET person_name=? WHERE role=? AND person_id=?",
                        name,
                        role,
                        person_id,
                    )
                else:
                    cursor.execute(
                        "INSERT INTO pj_salesperson_directory (role,person_id,person_name) VALUES (?,?,?)",
                        role,
                        person_id,
                        name,
                    )
                self.record_salesperson_history(
                    "NAME_EDIT" if before else "NAME_ADD",
                    year,
                    month,
                    role,
                    person_id,
                    before,
                    {"role": role, "person_id": person_id, "person_name": name},
                    reason,
                )
                changed = 0
                if apply_month:
                    record = cursor.execute(
                        "SELECT rows_json FROM pj_sales_structure_periods WHERE tahun=? AND bulan=? FOR UPDATE",
                        int(year),
                        int(month),
                    ).fetchone()
                    rows = json.loads(record[0])
                    old = json.loads(record[0])
                    for row in rows:
                        if (
                            row.get(role + "ID") not in (None, "")
                            and exact_identifier(row[role + "ID"]) == person_id
                            and row.get(role + "NAME") != name
                        ):
                            row[role + "NAME"] = name
                            changed += 1
                    if changed:
                        cursor.execute(
                            "UPDATE pj_sales_structure_periods SET rows_json=? WHERE tahun=? AND bulan=?",
                            json.dumps(rows),
                            int(year),
                            int(month),
                        )
                        self.record_salesperson_history(
                            "NAME_APPLY_MONTH",
                            year,
                            month,
                            role,
                            person_id,
                            old,
                            rows,
                            reason,
                        )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.autocommit = True
            return {"saved": True, "structure_rows_updated": changed}

    def salesperson_history(self, year, month, search="", page=1):
        """Return 20 newest entries per page; filter before counting/paging."""
        self.ensure_salesperson_directory()
        page = max(1, int(page))
        size = 20
        where = "tahun=? AND bulan=?"
        args = [int(year), int(month)]
        text = str(search or "").strip()[:150]
        if text:
            pattern = (
                "%"
                + text.replace("!", "!!").replace("%", "!%").replace("_", "!_")
                + "%"
            )
            where += " AND (reason LIKE ? ESCAPE '!' OR before_json LIKE ? ESCAPE '!' OR after_json LIKE ? ESCAPE '!' OR role LIKE ? ESCAPE '!' OR CAST(person_id AS CHAR) LIKE ? ESCAPE '!' OR source_pc LIKE ? ESCAPE '!' OR source_user LIKE ? ESCAPE '!' OR event_type LIKE ? ESCAPE '!')"
            args.extend([pattern] * 8)
        cursor = self.shared.connection.cursor()
        total = int(
            cursor.execute(
                "SELECT COUNT(*) FROM pj_salesperson_history WHERE " + where, *args
            ).fetchone()[0]
        )
        pages = max(1, (total + size - 1) // size)
        page = min(page, pages)
        rows = read_rows(
            cursor.execute(
                "SELECT * FROM pj_salesperson_history WHERE "
                + where
                + " ORDER BY history_id DESC LIMIT ? OFFSET ?",
                *args,
                size,
                (page - 1) * size
            )
        )
        return {
            "rows": rows,
            "page": page,
            "page_size": size,
            "total": total,
            "pages": pages,
        }
