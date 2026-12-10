"""Regression checks for .env parsing and PyMySQL parameter binding."""

import io, os, pathlib, sys, tempfile, unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from dotenv import set_key
from database_settings import read_database_settings
from mysql_transport import bind_statement


class SettingsTests(unittest.TestCase):
    def test_password_characters_are_literal_and_repr_redacts(self):
        with tempfile.TemporaryDirectory() as folder:
            p = pathlib.Path(folder) / ".env"
            p.write_text(
                "MYSQL_HOST=1.1.1.15\nMYSQL_DATABASE=pj_sales_quantum_v2\nMYSQL_PORT=3306\nMYSQL_USER=test_user\n"
            )
            secret = "sample # ; } ${literal} ' \\ ? %"
            set_key(p, "MYSQL_PASSWORD", secret)
            with patch.dict(os.environ, {}, clear=True):
                config = read_database_settings(folder)
            self.assertEqual(config.password, secret)
            self.assertNotIn(secret, repr(config))

    def test_process_environment_override(self):
        with tempfile.TemporaryDirectory() as folder:
            (pathlib.Path(folder) / ".env").write_text(
                "MYSQL_HOST=1.1.1.15\nMYSQL_DATABASE=pj_sales_quantum_v2\nMYSQL_USER=file_user\n"
            )
            with patch.dict(os.environ, {"MYSQL_USER": "process_user"}, clear=True):
                self.assertEqual(read_database_settings(folder).user, "process_user")

    def test_parameter_placeholders_preserve_literals(self):
        sql = "SELECT ?,'question? 50%',`column?`, ? % 2 /* ? */ -- ?\n"
        converted = bind_statement(sql)
        self.assertEqual(converted.count("%s"), 2)
        self.assertIn("'question? 50%%'", converted)
        self.assertIn("`column?`", converted)
        self.assertIn("%s %% 2", converted)


if __name__ == "__main__":
    unittest.main(verbosity=2)
