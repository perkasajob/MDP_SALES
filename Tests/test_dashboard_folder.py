"""Exercise folder HTTP requests while the sales worker is busy or starting.

No database connection or Explorer window is opened by these tests.
"""

import json
import pathlib
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import application


class FakeWorker:
    def __init__(self, path):
        self.model = {
            "busy": True,
            "status": "RUNNING",
            "period": {"output_folder": str(path.parent / "Saved Output")},
        }
        self.ready = threading.Event()
        self.ready.set()

    def snapshot(self):
        return dict(self.model)

    def submit_action(self, *args, **kwargs):
        raise AssertionError("Opening a folder must never use the database queue")

    def close_for_shutdown(self):
        self.model.update(busy=False, closing=True)


class DashboardFolderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = pathlib.Path(cls.temporary.name)
        cls.database = cls.root / "database.json"
        cls.database.write_text("{}")
        cls.worker = FakeWorker(cls.database)
        cls.worker_patch = patch.object(application, "DatabaseWorker", return_value=cls.worker)
        cls.opener_patch = patch.object(application.os, "startfile")
        cls.worker_patch.start()
        cls.opener = cls.opener_patch.start()
        cls.server = threading.Thread(
            target=application.start_local_dashboard,
            args=(cls.database, False, 0),
            daemon=True,
        )
        cls.server.start()
        marker = cls.root / "dashboard_session.json"
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        cls.url = json.loads(marker.read_text())["url"]
        page = urllib.request.urlopen(cls.url, timeout=5).read().decode()
        cls.token = re.search(r'name="local-token" content="([^"]+)"', page)[1]

    @classmethod
    def tearDownClass(cls):
        cls.request("shutdown")
        cls.server.join(timeout=5)
        cls.opener_patch.stop()
        cls.worker_patch.stop()
        cls.temporary.cleanup()
        if cls.server.is_alive():
            raise AssertionError("Dashboard did not stop")

    @classmethod
    def request(cls, action, payload=None, token=None):
        request = urllib.request.Request(
            cls.url + "api/" + action,
            json.dumps(payload or {}).encode(),
            {"Content-Type": "application/json", "X-Local-Token": token or cls.token},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)

    def setUp(self):
        self.opener.reset_mock()
        self.worker.model = {
            "busy": True,
            "status": "RUNNING",
            "period": {"output_folder": str(self.root / "Saved Output")},
        }

    def test_selected_folder_opens_while_busy(self):
        folder = self.root / "Chosen Output"
        self.assertTrue(self.request("open_output", {"output_folder": str(folder)}))
        self.assertTrue(folder.is_dir())
        self.opener.assert_called_once_with(str(folder))
        self.assertTrue(self.worker.snapshot()["busy"])

    def test_old_browser_uses_cached_folder(self):
        self.assertTrue(self.request("open_output"))
        self.opener.assert_called_once_with(str(self.root / "Saved Output"))

    def test_startup_has_default_folder_without_database(self):
        self.worker.model = {"busy": True, "status": "STARTING"}
        self.assertTrue(self.request("open_output"))
        self.opener.assert_called_once_with(str(self.root / "Output"))

    def test_relative_folder_is_resolved_from_application(self):
        self.assertTrue(self.request("open_output", {"output_folder": "Relative Output"}))
        self.opener.assert_called_once_with(str(self.root / "Relative Output"))

    def test_filesystem_error_is_reported_without_stopping_server(self):
        with self.assertRaises(urllib.error.HTTPError) as failure:
            self.request("open_output", {"output_folder": str(self.database)})
        self.assertEqual(failure.exception.code, 400)
        with failure.exception as response:
            self.assertTrue(json.load(response)["error"])
        self.opener.assert_not_called()
        with urllib.request.urlopen(self.url + "api/status", timeout=5) as response:
            self.assertTrue(json.load(response)["busy"])

    def test_request_still_requires_local_token(self):
        with self.assertRaises(urllib.error.HTTPError) as failure:
            self.request("open_output", token="invalid")
        self.assertEqual(failure.exception.code, 403)
        failure.exception.close()
        self.opener.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
