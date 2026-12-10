"""A dedicated, heartbeating MySQL advisory-lock session.

Only its owning thread uses this connection. It never reconnects after losing
ownership, and never kills another session. Idle disconnected locks expire in
90 seconds rather than the server's eight-hour default.
"""

import contextlib
import os
import socket
import threading
import uuid

LOCK_NAME = "pj_sales_quantum_v2_processing"


@contextlib.contextmanager
def processing_lease(store):
    store.ensure_live_connection()
    store.connection.cursor().execute(
        """CREATE TABLE IF NOT EXISTS pj_processing_lease (
        lock_name VARCHAR(64) PRIMARY KEY,token CHAR(32) NOT NULL,connection_id BIGINT NOT NULL,
        source_pc VARCHAR(255) NOT NULL,process_id BIGINT NOT NULL,active TINYINT NOT NULL,
        heartbeat DATETIME(6) NOT NULL,
        created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        modified DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
    )
    ready = threading.Event()
    stop = threading.Event()
    lost = threading.Event()
    result = {}
    token = uuid.uuid4().hex

    def worker():
        connection = None
        acquired = False
        try:
            connection = store.open_connection(timeout=10)
            connection.cursor().execute("SET SESSION wait_timeout=90")
            cursor = connection.cursor()
            acquired = (
                cursor.execute("SELECT GET_LOCK(?,0)", LOCK_NAME).fetchone()[0] == 1
            )
            if not acquired:
                owner = cursor.execute("SELECT IS_USED_LOCK(?)", LOCK_NAME).fetchone()[
                    0
                ]
                record = cursor.execute(
                    "SELECT source_pc,process_id FROM pj_processing_lease WHERE lock_name=? AND connection_id=?",
                    LOCK_NAME,
                    owner,
                ).fetchone()
                detail = (
                    (" (" + str(record[0]) + ", PID " + str(record[1]) + ")")
                    if record
                    else ""
                )
                result["error"] = RuntimeError(
                    "Proses lain masih memegang kunci MySQL"
                    + detail
                    + ". Jika koneksi proses lama terputus, tunggu hingga 90 detik lalu coba lagi. Kunci proses aktif tidak diambil paksa."
                )
                return
            identifier = cursor.execute("SELECT CONNECTION_ID()").fetchone()[0]
            result["connection_id"] = identifier
            cursor.execute(
                """INSERT INTO pj_processing_lease
                (lock_name,token,connection_id,source_pc,process_id,active,heartbeat)
                VALUES (?,?,?,?,?,1,CURRENT_TIMESTAMP(6))
                ON DUPLICATE KEY UPDATE token=VALUES(token),connection_id=VALUES(connection_id),
                source_pc=VALUES(source_pc),process_id=VALUES(process_id),active=1,heartbeat=CURRENT_TIMESTAMP(6)""",
                LOCK_NAME,
                token,
                identifier,
                socket.gethostname(),
                os.getpid(),
            )
            ready.set()
            while not stop.wait(15):
                owner = cursor.execute("SELECT IS_USED_LOCK(?)", LOCK_NAME).fetchone()[
                    0
                ]
                if owner != identifier:
                    raise RuntimeError("MySQL processing lock ownership was lost")
                cursor.execute(
                    "UPDATE pj_processing_lease SET heartbeat=CURRENT_TIMESTAMP(6) WHERE lock_name=? AND token=?",
                    LOCK_NAME,
                    token,
                )
        except Exception as error:
            if acquired:
                lost.set()
            result["error"] = error
        finally:
            ready.set()
            if connection:
                if acquired:
                    try:
                        connection.cursor().execute(
                            "UPDATE pj_processing_lease SET active=0,heartbeat=CURRENT_TIMESTAMP(6) WHERE lock_name=? AND token=?",
                            LOCK_NAME,
                            token,
                        )
                        connection.cursor().execute("SELECT RELEASE_LOCK(?)", LOCK_NAME)
                    except Exception:
                        lost.set()
                try:
                    connection.close()
                except Exception:
                    pass

    thread = threading.Thread(
        target=worker, name="MySQL processing heartbeat", daemon=True
    )
    store._processing_lease_lost = lost
    thread.start()
    if not ready.wait(20):
        stop.set()
        thread.join(12)
        raise RuntimeError(
            "Koneksi kunci MySQL tidak merespons. Periksa jaringan lalu coba lagi."
        )
    if result.get("error"):
        stop.set()
        thread.join(12)
        raise result["error"]
    try:
        yield
        store.assert_processing_lock()
    finally:
        stop.set()
        thread.join(12)
        # A failed release must never hide the original processing exception.
        # Closing the unpooled session releases its lock; a broken network is
        # bounded by wait_timeout on the server.
