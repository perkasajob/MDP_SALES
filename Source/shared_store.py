"""Authoritative V2 shared tables and decisions on MySQL.

Only the dedicated pj_sales_quantum_v2 database and pj_ tables can be written.
Connection settings come from .env; credentials are loaded directly from that file.
"""

import contextlib
import datetime
import decimal
import hashlib
import json
import pathlib
import re
from bootstrap import ROOT
import socket

import pymysql
from mysql_transport import Connection

# Each worker and processing lease owns a dedicated, unpooled connection.


def mysql_identifier(value):
    """Quote inspected database field names, including spaces and apostrophes."""
    return "`" + value.replace("`", "``") + "`"


class SharedStore:

    def __init__(self, application_folder):
        self.folder = pathlib.Path(application_folder)
        self.settings = json.loads((self.folder / "database.json").read_text())
        from database_settings import read_database_settings

        self.database_settings = read_database_settings(self.folder)
        self.settings.update(
            server=self.database_settings.host, database=self.database_settings.database
        )
        self.connection = self.open_connection()
        self.manifest = self.read_manifest()

    def close(self):
        self.connection.close()

    def append_workflow_event(self, state, status, detail):
        """Keep troubleshooting history visible across PCs, with server stamps."""
        self.connection.cursor().execute(
            "INSERT INTO pj_wflog (logged_at,run_id,step_no,status,detail,_pj_pc) VALUES (CURRENT_TIMESTAMP,?,?,?,?,?)",
            state["run_id"] or "",
            state["next_step"],
            str(status),
            str(detail),
            socket.gethostname(),
        )

    def open_connection(self, timeout=None):
        config = self.database_settings
        connection = Connection(
            pymysql.connect(
                host=config.host,
                port=config.port,
                user=config.user,
                password=config.password,
                database=config.database,
                charset="utf8mb4",
                collation="utf8mb4_unicode_ci",
                autocommit=True,
                connect_timeout=min(timeout or 20, 20),
                read_timeout=timeout or 180,
                write_timeout=timeout or 60,
            )
        )
        connection.autocommit = True
        connection.cursor().execute("SET time_zone='+07:00'")
        connection.cursor().execute("SET SESSION wait_timeout=120")
        connection.cursor().execute("SET SESSION sql_mode='NO_ENGINE_SUBSTITUTION'")
        if getattr(self, "_fixed_database", None) is not None:
            from run_scoping import ScopedConnection

            return ScopedConnection(connection, self._fixed_database)
        return connection

    def ensure_live_connection(self):
        """Reconnect only BEFORE work starts; never replay a transaction."""
        try:
            self.connection.cursor().execute("SELECT 1").fetchone()
        except pymysql.Error:
            try:
                self.connection.close()
            except pymysql.Error:
                pass
            self.connection = self.open_connection()

    def assert_processing_lock(self):
        event = getattr(self, "_processing_lease_lost", None)
        if event is not None and event.is_set():
            raise RuntimeError(
                "Koneksi kunci MySQL terputus. Proses dihentikan; periksa jaringan dan lanjutkan dari langkah tersimpan."
            )

    @contextlib.contextmanager
    def processing_lock(self):
        from mysql_processing_lease import processing_lease

        with processing_lease(self):
            yield

    def read_manifest(self):
        rows = (
            self.connection.cursor()
            .execute(
                "SELECT local_name,remote_name,columns_json FROM pj_table_manifest"
            )
            .fetchall()
        )
        return {r[0]: {"remote": r[1], "columns": json.loads(r[2])} for r in rows}

    def guarded_table(self, local_name):
        table = self.manifest[local_name]["remote"]
        if not re.fullmatch(r"pj_[a-z0-9_]+", table):
            raise ValueError("Unapproved shared table.")
        return mysql_identifier(table)

    def require_apl_source_for_period(self, period):
        """Check uploaded invoice dates before clearing any local work tables.

        The computer's current month is only a dashboard default. November
        invoices uploaded in December still belong to the selected November.
        """
        start = datetime.datetime(period.year, period.month, 1)
        end = (start + datetime.timedelta(days=32)).replace(day=1)
        count = (
            self.connection.cursor()
            .execute(
                "SELECT COUNT(*) FROM "
                + self.guarded_table("A_APL")
                + " WHERE TANGGAL>=? AND TANGGAL<?",
                start,
                end,
            )
            .fetchone()[0]
        )
        if not count:
            raise ValueError(
                f"Tidak ada data APL untuk {period.month:02d}/{period.year}. "
                "Pilih periode sesuai Billing Date pada CSV yang diunggah. "
                "Data kerja belum diubah."
            )
        return int(count)

    def publish_decision(self, local_name, row, keys):
        """Upsert one explicit user decision; reject races using the shared lease."""
        columns = self.manifest[local_name]["columns"]
        key = hashlib.sha256(
            json.dumps([str(row[k]) for k in keys], ensure_ascii=False).encode()
        ).hexdigest()
        cursor = self.connection.cursor()
        # Use the same case-insensitive natural-key comparison as Access.
        condition = " AND ".join(
            mysql_identifier(k)
            + (" COLLATE utf8mb4_unicode_ci" if isinstance(row[k], str) else "")
            + "=?"
            for k in keys
        )
        # Delete historical conflicting mappings for this exact natural key.
        owned_transaction = self.connection.autocommit
        if owned_transaction:
            self.connection.autocommit = False
        try:
            existing = cursor.execute(
                "SELECT _pj_row FROM "
                + self.guarded_table(local_name)
                + " WHERE "
                + condition
                + " ORDER BY _pj_row LIMIT 1",
                *[row[k] for k in keys],
            ).fetchone()
            if existing:
                cursor.execute(
                    "UPDATE "
                    + self.guarded_table(local_name)
                    + " SET "
                    + ",".join(mysql_identifier(c) + "=?" for c in columns)
                    + " WHERE _pj_row=?",
                    *[row.get(c) for c in columns],
                    existing[0],
                )
                cursor.execute(
                    "DELETE FROM "
                    + self.guarded_table(local_name)
                    + " WHERE "
                    + condition
                    + " AND _pj_row<>?",
                    *[row[k] for k in keys],
                    existing[0],
                )
            else:
                cursor.execute(
                    "INSERT INTO "
                    + self.guarded_table(local_name)
                    + " ("
                    + ",".join(map(mysql_identifier, columns))
                    + ") VALUES ("
                    + ",".join("?" for _ in columns)
                    + ")",
                    *[row.get(c) for c in columns],
                )
            if owned_transaction:
                self.connection.commit()
        except BaseException:
            if owned_transaction:
                self.connection.rollback()
            raise
        finally:
            if owned_transaction:
                self.connection.autocommit = True

    def publish_new_customers(self, workflow):
        """Keep the customer master shared without duplicating an existing key."""
        for row in workflow.read_rows(
            "SELECT c.* FROM E_Customer AS c INNER JOIN E_Upload_Customer_ERP AS u ON c.Customer=u.[Customer Name]"
        ):
            key = row["Customer"]
            if (
                not self.connection.cursor()
                .execute(
                    "SELECT 1 FROM pj_e_customer WHERE Customer COLLATE utf8mb4_unicode_ci=? LIMIT 1",
                    key,
                )
                .fetchone()
            ):
                self.publish_decision("E_Customer", row, ["Customer"])

    @staticmethod
    def tender_key(row):
        # Numeric identifiers normalize without float conversion. Invoice text
        # is untouched: leading zeroes and a literal '.0' can be meaningful.
        return (
            str(int(decimal.Decimal(str(row["comid"])))),
            str(int(decimal.Decimal(str(row["disid"])))),
            str(row["nomor_faktur"]).strip(),
            str(int(decimal.Decimal(str(row["proid"])))),
        )

    def tender_decisions(self):
        rows = (
            self.connection.cursor()
            .execute(
                "SELECT comid,disid,nomor_faktur,proid,is_tender FROM pj_sls_tender_review"
            )
            .fetchall()
        )
        decisions = {
            self.tender_key(
                dict(zip(["comid", "disid", "nomor_faktur", "proid"], r[:4]))
            ): False
            for r in rows
        }
        # The confirmed list is authoritative, including entries maintained
        # directly in MySQL. Review rows only remember that a question was seen.
        confirmed = (
            self.connection.cursor()
            .execute(
                "SELECT DISTINCT comid,disid,nomor_faktur,proid FROM pj_sls_tender"
            )
            .fetchall()
        )
        for row in confirmed:
            decisions[
                self.tender_key(
                    dict(zip(["comid", "disid", "nomor_faktur", "proid"], row))
                )
            ] = True
        return decisions

    def save_tender_decision(self, row, is_tender):
        """Record declines separately; pj_sls_tender contains confirmed tenders only."""
        key = self.tender_key(row)
        cursor = self.connection.cursor()
        self.connection.autocommit = False
        try:
            codes = row.get("KODE_PROD_LIST") or [row["KODE_PROD"]]
            cursor.execute(
                "INSERT INTO pj_sls_tender_review (comid,disid,nomor_faktur,proid,is_tender,KODE_PROD) VALUES (?,?,?,?,?,?) ON DUPLICATE KEY UPDATE is_tender=VALUES(is_tender),KODE_PROD=VALUES(KODE_PROD),reviewed_at=CURRENT_TIMESTAMP",
                *key,
                int(is_tender),
                ",".join(codes),
            )
            if is_tender:
                for code in codes:
                    cursor.execute(
                        "INSERT INTO pj_sls_tender (comid,disid,nomor_faktur,proid,KODE_PROD) VALUES (?,?,?,?,?) ON DUPLICATE KEY UPDATE confirmed_at=CURRENT_TIMESTAMP",
                        *key,
                        code,
                    )
            else:
                cursor.execute(
                    "DELETE FROM pj_sls_tender WHERE comid=? AND disid=? AND nomor_faktur=? AND proid=?",
                    *key,
                )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        finally:
            self.connection.autocommit = True
