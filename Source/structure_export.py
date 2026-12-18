"""Create the STRUKTUR_AREA import workbook from the saved monthly hierarchy."""
import base64
from collections import defaultdict
from io import BytesIO

from openpyxl import Workbook
from openpyxl.utils import get_column_letter

HEADERS = ("GSMID", "GSMNAME", "SMID", "SMNAME", "AMID", "AMNAME",
           "DMID", "DMNAME", "SPVID", "SPVNAME", "TPID", "TPNAME",
           "divid", "desc", "area", "Territory", "MSS")


def export_monthly_structure(engine, year, month):
    from sales_workflow import exact_identifier

    year, month = int(year), int(month)
    rows = engine.load_monthly_structure(year, month)["rows"]
    if not rows:
        raise ValueError("Struktur periode ini kosong.")
    # Geography belongs to the shared TP area master. Division is part of
    # the lookup because an ID alone does not identify a division's territory.
    areas = defaultdict(set)
    cursor = engine.shared.connection.cursor()
    for tp, division, area, territory in cursor.execute(
        "SELECT tpid,divurut,area,area_dist FROM pj_d_database_ql_tblarea WHERE tpid>0"
    ).fetchall():
        areas[int(tp), str(division or "").strip().upper()].add((area, territory))

    book = Workbook()
    sheet = book.active
    sheet.title = "STRUKTUR_AREA"
    sheet.append(HEADERS)
    missing = []
    for line, row in enumerate(rows, start=2):
        tp = exact_identifier(row["MRID"])
        matches = areas[tp, str(row.get("desc") or "").strip().upper()]
        if len(matches) > 1:
            raise ValueError(f"Master area memiliki beberapa wilayah untuk TP {tp}. Periksa sebelum ekspor.")
        area, territory = next(iter(matches), (None, None))
        if not area or not territory:
            missing.append(tp)
        values = {**row, "TPID": tp, "TPNAME": row.get("MRNAME"), "area": area,
                  "Territory": territory, "MSS": "MSS01"}
        for col, field in enumerate(HEADERS, 1):
            value = values.get(field)
            if value not in (None, "") and (field.endswith("ID") or field == "divid"):
                value = exact_identifier(value)
            cell = sheet.cell(line, col, value)
            if isinstance(value, str):
                cell.data_type = "s"  # Export literal names, even when they start with "=".
    for i, field in enumerate(HEADERS, 1):
        sheet.column_dimensions[get_column_letter(i)].width = (
            58 if field.endswith("NAME") or field == "area" else 18
        )
    stream = BytesIO()
    book.save(stream)
    return {"filename": f"STRUKTUR_AREA_{year:04d}{month:02d}.xlsx",
            "content": base64.b64encode(stream.getvalue()).decode("ascii"),
            "rows": len(rows), "missing": missing}
