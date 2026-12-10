"""PyMySQL transport for the typed workflow's small database interface.

Parameter values always go through PyMySQL binding. The adapter preserves the
cursor/transaction interface used by the verified financial calculation layer.
It neither pools connections nor reconnects inside an interrupted transaction.
"""

import datetime as dt
import decimal
import re
import pymysql
from pymysql.constants import FIELD_TYPE as FT

PROTECTED = re.compile(
    r"'(?:''|\\.|[^'\\])*'|\"(?:\"\"|\\.|[^\"\\])*\"|`(?:``|[^`])*`|--[^\r\n]*|/\*[\s\S]*?\*/|\#[^\r\n]*"
)


def bind_statement(statement):
    """Translate value placeholders, preserving quoted question marks.

    PyMySQL uses percent interpolation, so literal percent signs are doubled
    only when values are bound. This also preserves LIKE patterns and modulo.
    """
    parts = []
    offset = 0
    for match in PROTECTED.finditer(statement):
        parts.append(
            statement[offset : match.start()].replace("%", "%%").replace("?", "%s")
        )
        parts.append(match[0].replace("%", "%%"))
        offset = match.end()
    parts.append(statement[offset:].replace("%", "%%").replace("?", "%s"))
    return "".join(parts)


PYTHON_TYPES = {
    FT.DECIMAL: decimal.Decimal,
    FT.NEWDECIMAL: decimal.Decimal,
    FT.TINY: int,
    FT.SHORT: int,
    FT.LONG: int,
    FT.LONGLONG: int,
    FT.INT24: int,
    FT.YEAR: int,
    FT.FLOAT: float,
    FT.DOUBLE: float,
    FT.DATE: dt.date,
    FT.NEWDATE: dt.date,
    FT.DATETIME: dt.datetime,
    FT.TIMESTAMP: dt.datetime,
    FT.TIME: dt.timedelta,
    FT.BIT: bytes,
}


class Cursor:
    def __init__(self, connection):
        self.connection = connection
        self.native = connection.native.cursor()

    def __getattr__(self, name):
        return getattr(self.native, name)

    @property
    def description(self):
        if self.native.description is None:
            return None
        return tuple(
            (col[0], PYTHON_TYPES.get(col[1], str), *col[2:])
            for col in self.native.description
        )

    def execute(self, statement, *values):
        if len(values) == 1 and isinstance(values[0], (tuple, list)):
            values = tuple(values[0])
        self.native.execute(
            bind_statement(statement) if values else statement, values or None
        )
        return self

    def executemany(self, statement, records):
        self.native.executemany(bind_statement(statement), records)
        return self

    def __iter__(self):
        return iter(self.native)


class Connection:
    def __init__(self, native):
        self.native = native

    def __getattr__(self, name):
        return getattr(self.native, name)

    @property
    def autocommit(self):
        return self.native.get_autocommit()

    @autocommit.setter
    def autocommit(self, value):
        self.native.autocommit(bool(value))

    def cursor(self):
        return Cursor(self)

    def close(self):
        if self.native.open:
            self.native.close()
