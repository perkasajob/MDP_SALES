"""Local dashboard with a single database worker and shared MySQL master data.

The browser is the presentation layer. One Python worker owns the MySQL
connection, so edits and processing cannot race across HTTP requests.
"""

from __future__ import annotations
import concurrent.futures
import datetime as dt
import http.server
import json
import os
import pathlib
import queue
import secrets
import sys
import threading
import time
import traceback
import webbrowser
import argparse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from bootstrap import initialize_source_python

initialize_source_python()
from sales_workflow import SalesWorkflow, ProcessingPeriod


def serialize_local_value(value):
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return str(value)


def readable_error(error):
    if isinstance(error, TimeoutError) and not str(error):
        return "Waktu tunggu habis. Periksa status dan riwayat sebelum mencoba lagi."
    info = getattr(error, "excepinfo", None)
    return str(info[2]) if info and len(info) > 2 and info[2] else str(error)


def open_output_folder(database_path, data, snapshot):
    """Open the selected output directory without waiting for the sales worker.

    Explorer only needs a filesystem path. In particular, this action must not
    wait for a running report or attempt to reconnect to MySQL.
    """
    selected = data.get("output_folder") or snapshot.get("period", {}).get(
        "output_folder"
    )
    root = pathlib.Path(database_path).resolve().parent
    folder = pathlib.Path(selected).expanduser() if selected else root / "Output"
    if not folder.is_absolute():
        folder = root / folder
    folder = folder.resolve()
    folder.mkdir(exist_ok=True, parents=True)
    os.startfile(str(folder))
    return True


BUSY_ACTIONS = {
    "master_save": "Menyimpan data master",
    "run": "Menyiapkan data penjualan",
    "regenerate_reports": "Menyiapkan salinan laporan untuk diperbarui",
    "csv_import": "Menyimpan data APL",
    "customer_details_preview": "Memeriksa Customer Details",
    "customer_details_import": "Menyimpan Customer Details",
    "tp_save": "Menyimpan pilihan TP",
    "panel_save": "Menyimpan alokasi Panel",
}

# Searches can wait in the existing serial queue. Changes should never be
# applied later against a different report without the user's knowledge.
READ_ACTIONS = {
    "master_list", "sales_summary",
    "queue", "search", "csv_preview", "outlet_editor_companies",
    "outlet_tp_options", "outlet_tp_search", "outlet_tp_history",
    "outlet_editor_search", "outlet_editor_candidates", "salesperson_search",
    "salesperson_history", "structure_load", "structure_export",
    "pending_changes", "panel_search", "tp_queue", "tp_search", "person_id_preview",
}


class ActionBusy(Exception):
    """A normal scheduling conflict, separate from processing failures."""


class DatabaseWorker:
    """Serialize all database access and expose progress without blocking polling."""

    def __init__(self, path):
        self.path = path
        self.tasks = queue.Queue()
        self.lock = threading.Lock()
        self.model = {
            "busy": False,
            "status": "STARTING",
            "phase": "Membuka database",
            "step": 0,
            "detail": "",
            "messages": [],
        }
        self.ready = threading.Event()
        self.thread = threading.Thread(
            target=self.process_queued_database_actions, daemon=True
        )
        self.thread.start()

    def update_progress(self, update):
        # Hide SQL object names from the ordinary product flow. Detailed names
        # remain in WFLog for maintainers; users see the business stage instead.
        phase = update.get("phase", "")
        labels = {
            "1 APL": "1 · Persiapan APL",
            "2 NEW": "2 · Sales & outlet",
            "3 Quantum02": "3 · Pengolahan sales",
            "4 Quantum03": "4 · Laporan akhir",
            "5 MKTQL": "5 · Upload MKTQL",
            "6 ERP": "6 · Ekspor ERP",
        }
        for prefix, label in labels.items():
            if phase.startswith(prefix):
                update = {
                    **update,
                    "phase": label,
                    "detail": "Langkah "
                    + str(update.get("step", self.model.get("step", 0)))
                    + " dari "
                    + str(self.model.get("summary", {}).get("total_steps", 382)),
                }
                break
        if phase.startswith("Membaca sumber"):
            update = {
                **update,
                "detail": "Membaca data sumber dan menyiapkan ruang kerja MySQL.",
            }
        with self.lock:
            self.model.update(update)

    def publish_database_summary(self, engine):
        summary = engine.dashboard_summary()
        state = summary["state"]
        today = dt.date.today()
        pending = state["status"] not in ("READY", "COMPLETE")
        with self.lock:
            self.model.update(
                {
                    "summary": summary,
                    "status": state["status"],
                    "period": {
                        "year": int(state["run_year"]) if pending else today.year,
                        "month": int(state["run_month"]) if pending else today.month,
                        "output_folder": (
                            str(engine.get_saved_processing_period().output_folder)
                            if pending
                            else str(self.path.parent / "Output")
                        ),
                    },
                    "step": int(state["next_step"] or 1),
                }
            )

    def submit_action(self, name, payload=None):
        future = concurrent.futures.Future()
        with self.lock:
            if self.model.get("closing") and name != "shutdown":
                raise ValueError("Aplikasi sedang ditutup.")
            if not self.thread.is_alive():
                raise RuntimeError(self.model.get("error") or "Buka ulang aplikasi.")
            if name not in READ_ACTIONS and (
                self.model["busy"] or self.model["status"] == "STARTING"
            ):
                raise ActionBusy(self.model.get("activity") or "Menyiapkan aplikasi")
            if name in BUSY_ACTIONS:
                self.activity_started = time.monotonic()
                self.model.update(busy=True, activity=BUSY_ACTIONS[name])
                if name in ("run", "regenerate_reports"):
                    self.model.pop("error", None)
                    self.model.pop("background_error", None)
            self.tasks.put((name, payload or {}, future))
        return future

    def wait_for_action(self, name, data):
        # A handler timeout cannot cancel a running SQL transaction. Keep the
        # original request attached to its result, including a late failure.
        if not self.thread.is_alive():
            raise RuntimeError(self.snapshot().get("error") or "Koneksi database berhenti. Buka ulang aplikasi.")
        future = self.submit_action(name, data)
        while not future.done():
            concurrent.futures.wait([future], timeout=2)
            if not self.thread.is_alive() and not future.done():
                raise RuntimeError("Proses database berhenti. Periksa riwayat sebelum mencoba lagi.")
        return future.result()

    def close_for_shutdown(self, timeout=30):
        """Drain queued actions and release MySQL before stopping HTTP.

        Repeated shutdown requests wait on the same future. A busy processing
        run is never interrupted, and closing blocks newly submitted actions.
        """
        with self.lock:
            future = getattr(self, "shutdown_future", None)
            if future is None:
                if self.model["busy"] or self.model["status"] == "STARTING":
                    raise ValueError("Tunggu proses selesai sebelum menutup aplikasi.")
                self.model.update(closing=True, busy=True, status="CLOSING")
                future = self.shutdown_future = concurrent.futures.Future()
                if self.thread.is_alive():
                    self.tasks.put(("shutdown", {}, future))
                else:
                    future.set_result(True)
        try:
            future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            raise RuntimeError(
                "Koneksi database masih ditutup. Tunggu sebentar lalu coba Tutup aplikasi lagi."
            ) from None
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            raise RuntimeError("Aplikasi masih menyelesaikan penutupan koneksi.")
        with self.lock:
            self.model.update(status="CLOSED", busy=False)
        return True

    def process_queued_database_actions(self):
        try:
            engine = SalesWorkflow(self.path, self.update_progress)
            self.publish_database_summary(engine)
            self.ready.set()
            while True:
                name, data, future = self.tasks.get()
                try:
                    if name != "shutdown":
                        # Reconnect only before an action begins, never replay
                        # a partially executed transaction after network loss.
                        engine.shared.ensure_live_connection()
                        engine.database.connection = engine.shared.connection
                    if name in (
                        "panel_search",
                        "panel_save",
                        "tp_queue",
                        "tp_search",
                        "tp_save",
                        "regenerate_reports",
                    ):
                        engine.select_stored_report_period(
                            data.get("year", engine.period.year),
                            data.get("month", engine.period.month),
                        )
                    if name == "shutdown":
                        try:
                            engine.close()
                        except Exception as error:
                            future.set_exception(error)
                        else:
                            future.set_result(True)
                        break
                    if name == "run":
                        engine.run_until_manual_input_or_completion(
                            ProcessingPeriod(
                                int(data["year"]),
                                int(data["month"]),
                                pathlib.Path(data["output_folder"]),
                            )
                        )
                        self.publish_database_summary(engine)
                        result = True
                    elif name == "customer_details_preview":
                        import base64
                        from customer_details import stage_customer_details

                        result = stage_customer_details(
                            engine,
                            data["filename"],
                            base64.b64decode(data["content"], validate=True),
                        )
                        with self.lock:
                            self.model.pop("error", None)
                            self.model["detail"] = (
                                "Customer Details diperiksa; tinjau konflik pada preview."
                            )
                    elif name == "customer_details_import":
                        from customer_details import publish_customer_details

                        result = publish_customer_details(engine, data["upload_id"])
                        with self.lock:
                            self.model.pop("error", None)
                    elif name == "csv_preview":
                        import base64
                        from distributor_csv import stage_distributor_upload

                        result = stage_distributor_upload(
                            engine.path.parent,
                            data["filename"],
                            base64.b64decode(data["content"], validate=True),
                        )
                    elif name == "csv_import":
                        from distributor_csv import publish_distributor_upload

                        result = publish_distributor_upload(engine, data["upload_id"])
                        self.publish_database_summary(engine)
                    elif name == "import_apl":
                        raise ValueError(
                            "Gunakan Upload CSV distributor; Autodistri.mdb tidak lagi digunakan."
                        )
                    elif name == "outlet_tp_options":
                        result = engine.outlet_tp_editor_options()
                    elif name == "outlet_tp_search":
                        result = engine.search_outlet_tp_assignments(
                            data.get("search", ""),
                            data.get("company"),
                            data.get("unassigned") is True,
                        )
                    elif name == "outlet_tp_save":
                        result = engine.save_outlet_tp_assignment(
                            data["comid"],
                            data["outid"],
                            data["division"],
                            data.get("tpid"),
                            data.get("version"),
                            data.get("reason", ""),
                        )
                    elif name == "outlet_tp_history":
                        result = engine.outlet_tp_assignment_history(
                            data["comid"], data["outid"], data.get("page", 1)
                        )
                    elif name == "outlet_editor_companies":
                        result = engine.matching_editor_companies()
                    elif name == "outlet_editor_search":
                        result = engine.search_existing_outlet_mappings(
                            data.get("search", ""), data.get("company")
                        )
                    elif name == "outlet_editor_candidates":
                        result = engine.search_replacement_outlets(
                            data["company"], data.get("search", "")
                        )
                    elif name == "outlet_editor_save":
                        result = engine.correct_saved_outlet_mapping(
                            data["mapping_row"],
                            data["version"],
                            data["new_outid"],
                            data.get("reason", ""),
                        )
                    elif name == "salesperson_search":
                        with engine.exclusive_processing_lease():
                            result = engine.search_salesperson_directory(
                                data.get("role"), data.get("search", "")
                            )
                    elif name in ("person_id_preview", "person_id_confirm"):
                        from salesperson_id_change import change_salesperson_id

                        result = change_salesperson_id(engine, data, confirm=name == "person_id_confirm")
                    elif name == "salesperson_save":
                        result = engine.save_salesperson_name(
                            data["year"],
                            data["month"],
                            data["role"],
                            data["person_id"],
                            data["person_name"],
                            data.get("version"),
                            data.get("reason", ""),
                            data.get("apply_month", False) is True,
                        )
                    elif name == "salesperson_history":
                        result = engine.salesperson_history(
                            data["year"],
                            data["month"],
                            data.get("search", ""),
                            data.get("page", 1),
                        )
                    elif name == "master_list":
                        from master_data import master_rows

                        result = master_rows(engine.database.raw.cursor(), data["kind"])
                    elif name == "master_save":
                        from master_data import save_master

                        result = save_master(engine, data)
                    elif name == "sales_summary":
                        from sales_summary import sales_summary

                        result = sales_summary(engine.database.raw.cursor(), data)
                    elif name == "structure_export":
                        from structure_export import export_monthly_structure

                        with engine.exclusive_processing_lease():
                            result = export_monthly_structure(engine, data["year"], data["month"])
                    elif name == "structure_load":
                        with engine.exclusive_processing_lease():
                            result = engine.load_monthly_structure(
                                data["year"], data["month"]
                            )
                            from salesperson_directory import version

                            result["version"] = version(result["rows"])
                    elif name == "structure_save":
                        result = engine.save_monthly_structure_row(
                            data["year"],
                            data["month"],
                            data["row"],
                            data.get("reason", ""),
                            data.get("version"),
                        )
                    elif name == "pending_changes":
                        result = engine.pending_report_changes(data["year"], data["month"])
                    elif name == "panel_search":
                        result = engine.search_panel_sales(
                            data.get("field", "outlet"), data.get("search", "")
                        )
                    elif name == "panel_save":
                        result = engine.save_panel_allocations(
                            data["key"],
                            data["allocations"],
                            data.get("whole_invoice", False) is True,
                        )
                    elif name == "tp_queue":
                        result = engine.list_report_rows_without_tp()
                    elif name == "tp_search":
                        result = engine.search_tp_hierarchy_candidates(
                            data.get("search", "")
                        )
                    elif name == "tp_save":
                        result = engine.save_manual_tp_assignment(
                            data["assignment_key"], data["hierarchy_key"]
                        )
                    elif name == "regenerate_reports":
                        engine.regenerate_reports_after_tp_assignment()
                        self.publish_database_summary(engine)
                        result = True
                    elif name == "queue":
                        status = engine.get_processing_state()["status"]
                        kind = (
                            "tender"
                            if status == "WAITING_TENDER"
                            else "product" if status == "WAITING_PRODUCT" else "outlet"
                        )
                        rows = (
                            engine.list_pending_tender_reviews()
                            if kind == "tender"
                            else (
                                engine.list_unmapped_products()
                                if kind == "product"
                                else engine.list_unmatched_outlets()
                            )
                        )
                        result = {"kind": kind, "rows": rows}
                    elif name == "tender":
                        engine.save_user_tender_decision(
                            data["company"],
                            data["distributor"],
                            data["invoice"],
                            data["product"],
                            data["is_tender"],
                        )
                        self.publish_database_summary(engine)
                        result = True
                    elif name == "search":
                        result = (
                            engine.search_product_candidates(data.get("search", ""))
                            if data["kind"] == "product"
                            else engine.search_outlet_candidates(
                                data["company"], data.get("search", "")
                            )
                        )
                    elif name == "match":
                        if data["kind"] == "product":
                            engine.save_user_selected_product_match(
                                data["company"],
                                data["distributor"],
                                data["code"],
                                data.get("name", ""),
                                data["selected_id"],
                            )
                        else:
                            engine.save_user_selected_outlet_match(
                                data["company"],
                                data["distributor"],
                                data["code"],
                                data["selected_id"],
                            )
                        self.publish_database_summary(engine)
                        result = True
                    elif name == "new_outlet":
                        result = engine.create_local_outlet_for_selected_queue_row(
                            data["company"], data["distributor"], data["code"]
                        )
                        self.publish_database_summary(engine)
                    else:
                        raise ValueError("Perintah tidak dikenal.")
                    self.finish_action(name)
                    future.set_result(result)
                except Exception as error:
                    detail = readable_error(error)
                    # This card displays validation errors beside its form.
                    # A missing reason/stale edit must not replace the last
                    # completed sales run's progress with a persistent error.
                    if not name.startswith("outlet_tp_") and name not in ("tp_save", "master_list", "master_save", "sales_summary"):
                        with self.lock:
                            self.model.update({"error": detail, "detail": detail})
                            if name in ("run", "regenerate_reports"):
                                self.model["background_error"] = {
                                    "id": secrets.token_hex(8),
                                    "traceback": traceback.format_exc(),
                                }
                    if name in ("run", "regenerate_reports"):
                        try:
                            self.publish_database_summary(engine)
                        except Exception:
                            pass
                    log = self.path.parent / "logs"
                    log.mkdir(exist_ok=True)
                    (log / "python_errors.log").open("a", encoding="utf-8").write(
                        dt.datetime.now().isoformat()
                        + " "
                        + traceback.format_exc()
                        + "\n"
                    )
                    self.finish_action(name)
                    future.set_exception(error)
        except Exception as error:
            with self.lock:
                self.model.update(status="FAILED", busy=False, activity=None, error=readable_error(error),
                                  background_error={"id": secrets.token_hex(8),
                                                    "traceback": traceback.format_exc()})
            self.ready.set()
        finally:
            pass

    def finish_action(self, name):
        # A search finishing ahead of a queued report must not clear its busy flag.
        if name in BUSY_ACTIONS:
            with self.lock:
                self.model.update(busy=False, activity=None)

    def snapshot(self):
        with self.lock:
            state = dict(self.model)
            if state.get("activity"):
                state["elapsed_seconds"] = int(time.monotonic() - self.activity_started)
            return state


def start_local_dashboard(database_path, open_browser=True, port=0):
    import socket

    # Windows SO_REUSEADDR can otherwise allow two application versions to
    # serve the same port. Reuse an existing dashboard before starting a worker.
    if port:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                print(f"Dashboard sudah berjalan: http://127.0.0.1:{port}/", flush=True)
                if open_browser:
                    webbrowser.open(f"http://127.0.0.1:{port}/")
                return
        except OSError:
            pass
    database_path = pathlib.Path(database_path).resolve()
    if not (database_path.parent / "database.json").is_file():
        raise RuntimeError(
            "database.json tidak ditemukan. Salin seluruh folder aplikasi agar semua PC memakai sumber bersama yang sama."
        )
    worker = DatabaseWorker(database_path)
    worker.ready.wait(30)
    token = secrets.token_urlsafe(32)
    # Read editable sibling assets when available; packaged assets are fallback.
    editable = database_path.parent / "Source"
    assets = (
        editable
        if (editable / "dashboard.html").exists()
        else pathlib.Path(getattr(sys, "_MEIPASS", pathlib.Path(__file__).parent))
    )

    class RequestHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_one_request(self):
            try:
                super().handle_one_request()
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                # A tab can disappear during a status poll or static file read.
                self.close_connection = True

        def send_json(self, value, status=200):
            body = json.dumps(value, default=serialize_local_value).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                # The client is gone. Never attempt a second HTTP response.
                self.close_connection = True

        def do_GET(self):
            if self.path in (
                "/dashboard.css",
                "/dashboard.js",
                "/api-client.js",
                "/management.js",
                "/management.css",
                "/structure.js",
                "/outlet-matching.js",
                "/outlet-tp.js",
                "/history.js",
            ):
                filename = self.path[1:]
                body = (assets / filename).read_bytes()
                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    (
                        "text/css"
                        if filename.endswith(".css")
                        else "application/javascript"
                    )
                    + "; charset=utf-8",
                )
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.split("?")[0] in (
                "/",
                "/structure",
                "/outlet-matching",
                "/history",
                "/products", "/branches", "/reports", "/performance",
            ):
                filename = {
                    "/structure": "structure.html",
                    "/outlet-matching": "outlet-matching.html",
                    "/history": "history.html",
                    "/products": "management.html",
                    "/branches": "management.html",
                    "/reports": "management.html",
                    "/performance": "management.html",
                }.get(self.path.split("?")[0], "dashboard.html")
                page = (
                    (assets / filename)
                    .read_text(encoding="utf-8")
                    .replace("__TOKEN__", token)
                    .encode()
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
                )
                self.end_headers()
                self.wfile.write(page)
            elif self.path == "/api/status":
                state = worker.snapshot()
                if self.headers.get("X-Local-Token") != token:
                    state.pop("background_error", None)
                self.send_json(state)
            else:
                self.send_json({"error": "Not found"}, 404)

        def do_POST(self):
            # Loopback binding + an unguessable request token prevent another
            # website from issuing matching/file-write requests to this service.
            if self.headers.get("X-Local-Token") != token:
                return self.send_json({"error": "Invalid local request"}, 403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size > (
                    28 * 1024 * 1024
                    if self.path
                    in ("/api/csv_preview", "/api/customer_details_preview")
                    else 16000
                ):
                    raise ValueError("Permintaan terlalu besar.")
                data = json.loads(self.rfile.read(size) or b"{}")
                action = self.path.removeprefix("/api/")
                if action in ("global_history", "global_history_detail"):
                    # A private read connection keeps history available while
                    # the serialized sales worker is processing another task.
                    if not worker.ready.is_set():
                        raise ValueError(
                            "Aplikasi sedang dibuka. Muat ulang riwayat sebentar lagi."
                        )
                    from global_history import GlobalHistory
                    from shared_store import SharedStore

                    store = SharedStore(database_path.parent)
                    try:
                        history = GlobalHistory(store)
                        result = (
                            history.list_entries(
                                data.get("source", ""),
                                data.get("search", ""),
                                data.get("date_from"),
                                data.get("date_to"),
                                data.get("errors_only") is True,
                                data.get("page", 1),
                                data.get("as_of"),
                            )
                            if action == "global_history"
                            else history.entry_details(data["source"], data["event_id"])
                        )
                        return self.send_json(result)
                    finally:
                        store.close()
                if worker.snapshot().get("closing") and action != "shutdown":
                    raise ValueError("Aplikasi sedang ditutup.")
                if action == "open_output":
                    # Keep filesystem actions outside the database queue and
                    # its busy guard, including while MySQL is unavailable.
                    return self.send_json(
                        open_output_folder(database_path, data, worker.snapshot())
                    )
                if action in ("run", "regenerate_reports"):
                    worker.submit_action(action, data)
                    return self.send_json({"accepted": True}, 202)
                if action == "shutdown":
                    worker.close_for_shutdown()
                    self.send_json({"closed": True})
                    threading.Thread(target=server.shutdown, daemon=True).start()
                    return
                if action not in (
                    "queue",
                    "search",
                    "match",
                    "new_outlet",
                    "tender",
                    "import_apl",
                    "customer_details_preview",
                    "customer_details_import",
                    "csv_preview",
                    "csv_import",
                    "outlet_editor_companies",
                    "outlet_tp_options",
                    "outlet_tp_search",
                    "outlet_tp_save",
                    "outlet_tp_history",
                    "outlet_editor_search",
                    "outlet_editor_candidates",
                    "outlet_editor_save",
                    "salesperson_search",
                    "person_id_preview",
                    "person_id_confirm",
                    "salesperson_save",
                    "salesperson_history",
                    "master_list", "master_save", "sales_summary",
                    "structure_export",
                    "structure_load",
                    "structure_save",
                    "pending_changes",
                    "panel_search",
                    "panel_save",
                    "tp_queue",
                    "tp_search",
                    "tp_save",
                ):
                    raise ValueError("Perintah tidak dikenal.")
                self.send_json(worker.wait_for_action(action, data))
            except ActionBusy as busy:
                self.send_json({"error": f"{busy}. Coba lagi setelah proses selesai."}, 409)
            except Exception as error:
                self.send_json({"error": readable_error(error), "traceback": traceback.format_exc()}, 400)

    class ExclusiveDashboardServer(http.server.ThreadingHTTPServer):
        allow_reuse_address = False

        def server_bind(self):
            if os.name == "nt":
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    server = ExclusiveDashboardServer(("127.0.0.1", port), RequestHandler)
    url = f"http://127.0.0.1:{server.server_port}/"
    # Persist only a local address/token for automated verification of this app;
    # the executable never listens on the LAN or an external interface.
    info = database_path.parent / "dashboard_session.json"
    info.write_text(
        json.dumps({"url": url, "pid": os.getpid(), "python": sys.version.split()[0]})
    )
    print(f"Dashboard: {url}", flush=True)
    print(
        "Biarkan jendela ini terbuka. Gunakan Tutup aplikasi pada dashboard untuk keluar.",
        flush=True,
    )
    if worker.snapshot().get("error"):
        print("Database: " + worker.snapshot()["error"], flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
        # Remove only this process's session marker, never a newer dashboard's.
        try:
            if json.loads(info.read_text())["pid"] == os.getpid():
                info.unlink()
        except (OSError, ValueError, KeyError):
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=56659)
    args = parser.parse_args()
    base = (
        pathlib.Path(sys.executable).parent
        if getattr(sys, "frozen", False)
        else pathlib.Path(__file__).resolve().parents[1]
    )
    path = pathlib.Path(args.database) if args.database else base / "database.json"
    try:
        start_local_dashboard(path, not args.no_browser, args.port)
    except Exception as error:
        # Console launchers must show failures and return a failing exit code.
        # Preserve a traceback for installations launched without a console.
        log = base / "Logs"
        log.mkdir(exist_ok=True)
        with (log / "python_errors.log").open("a", encoding="utf-8") as output:
            output.write(
                dt.datetime.now().isoformat() + " " + traceback.format_exc() + "\n"
            )
        if sys.stderr is not None:
            print(
                "Dashboard gagal dibuka: " + readable_error(error),
                file=sys.stderr,
                flush=True,
            )
        elif os.name == "nt":
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, str(error), "Sales Quantum V2", 0x10)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
