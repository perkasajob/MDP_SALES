"""
PT. Quantum Laboratories Internasional
"""

from dataclasses import dataclass, field
import os
import pathlib
from dotenv import dotenv_values


@dataclass(frozen=True)
class DatabaseSettings:
    host: str
    port: int
    database: str
    user: str
    password: str = field(default="", repr=False)


def read_database_settings(folder):
    path = pathlib.Path(folder) / ".env"
    if not path.is_file():
        raise ValueError(
            ".env tidak ditemukan. Salin .env.example menjadi .env dan isi koneksi database."
        )
    values = dotenv_values(path, interpolate=False, encoding="utf-8-sig")

    def get(name, default=""):
        value = os.environ.get(name, values.get(name, default))
        return default if value is None else value

    try:
        port = int(get("MYSQL_PORT", "3306"))
    except ValueError:
        raise ValueError("MYSQL_PORT harus berupa angka.") from None
    if not 1 <= port <= 65535:
        raise ValueError("MYSQL_PORT tidak valid.")
    settings = DatabaseSettings(
        get("MYSQL_HOST").strip(),
        port,
        get("MYSQL_DATABASE").strip(),
        get("MYSQL_USER"),
        get("MYSQL_PASSWORD"),
    )
    if settings.host != "1.1.1.15" or settings.database != "pj_sales_quantum_v2":
        raise ValueError("Shared destination must be 1.1.1.15 / pj_sales_quantum_v2.")
    if not settings.user:
        raise ValueError("Isi MYSQL_USER di .env.")
    return settings
