"""Edit global outlet/TP assignments without requiring a completed report.

Zero is an intentional empty TP, not a missing browser value. Mapping and
history are committed together; an optimistic version prevents stale edits.
"""

import getpass
import json
import socket

from outlet_matching_editor import mapping_version, query_rows, search_pattern


class OutletTPEditorMixin:
    def ensure_outlet_tp_editor(self):
        self.ensure_direct_outlet_tp_table()
        if getattr(self, "_outlet_tp_editor_ready", False):
            return
        self.shared.connection.cursor().execute(
            """CREATE TABLE IF NOT EXISTS pj_outlet_tp_history (
            history_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            comid BIGINT NOT NULL,outid BIGINT NOT NULL,division VARCHAR(80) NOT NULL,
            old_tpid BIGINT,new_tpid BIGINT NOT NULL,
            before_json LONGTEXT,after_json LONGTEXT NOT NULL,reason VARCHAR(500) NOT NULL,
            source_pc VARCHAR(255) NOT NULL,source_user VARCHAR(255) NOT NULL,
            created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
            INDEX pj_outlet_tp_history_key(comid,outid,division,history_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
        )
        self._outlet_tp_editor_ready = True

    def outlet_tp_editor_options(self):
        """Use the shared directory, independent of the dashboard month."""
        self.ensure_outlet_tp_editor()
        cursor = self.shared.connection.cursor()
        divisions = {
            str(row[0]).strip().upper()
            for row in cursor.execute(
                "SELECT DISTINCT division FROM pj_outlet_tp"
            ).fetchall()
            if row[0]
        }
        structure = self.shared.guarded_table("D_database_ql_tblstruktur")
        divisions.update(
            str(row[0]).strip().upper()
            for row in cursor.execute(
                "SELECT DISTINCT `desc` FROM " + structure + " WHERE `desc` IS NOT NULL"
            ).fetchall()
            if str(row[0]).strip()
        )
        companies = query_rows(
            cursor.execute(
                "SELECT comid,nama_comid FROM pj_d_sales_communication_points WHERE comid>0 ORDER BY nama_comid"
            )
        )
        for company in companies:
            company["comid"] = int(company["comid"])
        return {
            "divisions": sorted(divisions),
            "companies": companies,
            "people": query_rows(
                cursor.execute(
                    "SELECT person_id,person_name FROM pj_salesperson_directory WHERE role='MR' AND person_id>0 ORDER BY person_name,person_id"
                )
            ),
        }

    def search_outlet_tp_assignments(self, search="", company=None, unassigned=False):
        """Return 50 outlets and their division mappings, including new outlets.

        Master aliases are grouped before limiting so duplicate master rows
        cannot hide outlets. All matching and display data comes from MySQL.
        """
        from sales_workflow import exact_identifier

        self.ensure_outlet_tp_editor()
        pattern = search_pattern(search)
        where = """o.comid>0 AND o.outid>0 AND
            (o.nama LIKE ? ESCAPE '!' OR o.alamat_ktr LIKE ? ESCAPE '!'
            OR CAST(o.outid AS CHAR) LIKE ? ESCAPE '!' OR EXISTS (
                SELECT 1 FROM pj_outlet_tp m LEFT JOIN pj_salesperson_directory p
                ON p.role='MR' AND p.person_id=m.tpid
                WHERE m.comid=o.comid AND m.outid=o.outid
                AND (p.person_name LIKE ? ESCAPE '!' OR CAST(m.tpid AS CHAR) LIKE ? ESCAPE '!')))"""
        args = [pattern] * 5
        if company not in (None, ""):
            where += " AND o.comid=?"
            args.append(exact_identifier(company))
        if unassigned:
            where += """ AND (NOT EXISTS (SELECT 1 FROM pj_outlet_tp m
                WHERE m.comid=o.comid AND m.outid=o.outid) OR EXISTS (
                SELECT 1 FROM pj_outlet_tp m WHERE m.comid=o.comid AND m.outid=o.outid AND m.tpid=0))"""
        cursor = self.shared.connection.cursor()
        try:
            exact_outlet = exact_identifier(str(search).strip())
        except (ValueError, ArithmeticError):
            exact_outlet = 0
        rows = query_rows(
            cursor.execute(
                """SELECT o.comid,o.outid,MAX(o.nama) AS outlet,
            MAX(o.alamat_ktr) AS address,MAX(o.kabupaten) AS city
            FROM pj_d_sales_outlet o WHERE """
                + where
                + """
            GROUP BY o.comid,o.outid ORDER BY (o.outid=?) DESC,outlet,o.comid,o.outid LIMIT 51""",
                *args,
                exact_outlet
            )
        )
        more = len(rows) > 50
        rows = rows[:50]
        for row in rows:
            row["comid"], row["outid"] = int(row["comid"]), int(row["outid"])
            mappings = query_rows(
                cursor.execute(
                    "SELECT * FROM pj_outlet_tp WHERE comid=? AND outid=? ORDER BY division",
                    row["comid"],
                    row["outid"],
                )
            )
            for mapping in mappings:
                mapping["version"] = mapping_version(mapping)
            row["mappings"] = mappings
        return {"rows": rows, "more": more}

    def save_outlet_tp_assignment(
        self, company, outlet, division, tpid, expected_version, reason
    ):
        """Save one division only. Clearing uses 0 and retains an audit trail."""
        from sales_workflow import exact_identifier

        company, outlet = map(exact_identifier, (company, outlet))
        tpid = exact_identifier(0 if tpid in (None, "") else tpid)
        division = str(division or "").strip().upper()
        reason = str(reason or "").strip()
        if not company or not outlet or not division or len(division) > 80:
            raise ValueError("Pilih outlet dan divisi yang valid.")
        if not reason or len(reason) > 500:
            raise ValueError("Isi alasan perubahan (maksimum 500 karakter).")
        with self.exclusive_processing_lease():
            options = self.outlet_tp_editor_options()
            if division not in options["divisions"]:
                raise ValueError("Divisi tidak tersedia. Muat ulang daftar outlet.")
            connection = self.shared.connection
            connection.autocommit = False
            try:
                cursor = connection.cursor()
                if not cursor.execute(
                    "SELECT 1 FROM pj_d_sales_outlet WHERE comid=? AND outid=? LIMIT 1",
                    company,
                    outlet,
                ).fetchone():
                    raise ValueError("Outlet tidak tersedia pada perusahaan ini.")
                if (
                    tpid
                    and not cursor.execute(
                        "SELECT 1 FROM pj_salesperson_directory WHERE role='MR' AND person_id=?",
                        tpid,
                    ).fetchone()
                ):
                    raise ValueError("Pilih TP dari daftar atau kosongkan TP.")
                found = query_rows(
                    cursor.execute(
                        "SELECT * FROM pj_outlet_tp WHERE comid=? AND outid=? AND division=? FOR UPDATE",
                        company,
                        outlet,
                        division,
                    )
                )
                before = found[0] if found else None
                if (
                    len(found) > 1
                    or (mapping_version(before) if before else None) != expected_version
                ):
                    raise ValueError(
                        "Assignment sudah berubah di PC lain. Cari dan pilih outlet kembali."
                    )
                if before and int(before["tpid"]) == tpid:
                    raise ValueError("TP belum berubah.")
                if before:
                    cursor.execute(
                        """UPDATE pj_outlet_tp SET tpid=?,source='manual_outlet_tp_editor',
                        modified=CURRENT_TIMESTAMP(6) WHERE comid=? AND outid=? AND division=?""",
                        tpid,
                        company,
                        outlet,
                        division,
                    )
                else:
                    cursor.execute(
                        "INSERT INTO pj_outlet_tp (comid,outid,division,tpid,source) VALUES (?,?,?,?,'manual_outlet_tp_editor')",
                        company,
                        outlet,
                        division,
                        tpid,
                    )
                after = query_rows(
                    cursor.execute(
                        "SELECT * FROM pj_outlet_tp WHERE comid=? AND outid=? AND division=?",
                        company,
                        outlet,
                        division,
                    )
                )[0]
                cursor.execute(
                    """INSERT INTO pj_outlet_tp_history
                    (comid,outid,division,old_tpid,new_tpid,before_json,after_json,reason,source_pc,source_user)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    company,
                    outlet,
                    division,
                    before["tpid"] if before else None,
                    tpid,
                    (
                        json.dumps(before, default=str, ensure_ascii=False)
                        if before
                        else None
                    ),
                    json.dumps(after, default=str, ensure_ascii=False),
                    reason,
                    socket.gethostname(),
                    getpass.getuser(),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.autocommit = True
        return {
            "saved": True,
            "message": "Assignment tersimpan. Buat ulang laporan untuk menerapkan pada bulan yang dipilih. Alokasi Panel tetap berlaku.",
        }

    def outlet_tp_assignment_history(self, company, outlet, page=1):
        """Only the selected outlet; newest 20 changes per page."""
        from sales_workflow import exact_identifier

        self.ensure_outlet_tp_editor()
        company, outlet = map(exact_identifier, (company, outlet))
        cursor = self.shared.connection.cursor()
        total = int(
            cursor.execute(
                "SELECT COUNT(*) FROM pj_outlet_tp_history WHERE comid=? AND outid=?",
                company,
                outlet,
            ).fetchone()[0]
        )
        pages = max(1, (total + 19) // 20)
        page = min(max(1, int(page)), pages)
        rows = query_rows(
            cursor.execute(
                "SELECT * FROM pj_outlet_tp_history WHERE comid=? AND outid=? ORDER BY history_id DESC LIMIT 20 OFFSET ?",
                company,
                outlet,
                (page - 1) * 20,
            )
        )
        return {"rows": rows, "page": page, "pages": pages, "total": total}
