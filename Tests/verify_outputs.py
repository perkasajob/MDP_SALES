"""Check the eight saved workbook layouts without changing them."""

import datetime as dt
import json
import pathlib
import sys
import zipfile
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Source"))
import bootstrap
from openpyxl import load_workbook

summary = []
headers = {}
expected = {
    "REPORT_HARIAN_OUTLET_GPASLI.xlsx": 541,
    "REPORT_HARIAN_GP.xlsx": 541,
    "REPORT_HARIAN_QL.xlsx": 541,
    "REPORT_QL2.xlsx": 541,
    "REPORT_QL1.xlsx": 0,
    "REPORT_N1.xlsx": 0,
    "Sales_Invoice.xlsx": 541,
    "Customer_Baru.xlsx": 0,
}
for filename, count in expected.items():
    book = load_workbook(ROOT / "Output" / filename, read_only=True, data_only=False)
    assert len(book.worksheets) == 1
    sheet = book.active
    records = list(sheet.iter_rows())
    heading = [c.value for c in records[0]] if records else []
    data = [row for row in records[1:] if any(c.value is not None for c in row)]
    assert len(data) == count, (filename, len(data))
    assert not {"created", "modified"} & set(heading)
    assert not any(cell.data_type == "e" for row in records for cell in row)
    headers[filename] = heading
    if filename == "Sales_Invoice.xlsx":
        assert len(heading) == 23
    if filename == "REPORT_HARIAN_GP.xlsx":
        assert all(
            str(row[heading.index("Sales Person")].value).endswith("_QL2")
            for row in data
        )
        datecol = heading.index("tanggal_faktur")
        assert all(isinstance(row[datecol].value, dt.date) for row in data)
        assert all(
            not isinstance(row[datecol].value, dt.datetime)
            or row[datecol].value.time() == dt.time()
            for row in data
        )
        assert all("h" not in row[datecol].number_format.lower() for row in data)
        assert {row[heading.index("bulan")].value for row in data} == {12}
    if filename == "REPORT_QL2.xlsx":
        with zipfile.ZipFile(ROOT / "Output" / filename) as archive:
            relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            assert all(
                not node.attrib.get("Target", "").startswith("/")
                for node in relationships
            )
    summary.append(
        {
            "file": filename,
            "rows": len(data),
            "columns": len(heading),
            "worksheet": sheet.title,
        }
    )
    book.close()
assert (
    headers["REPORT_HARIAN_QL.xlsx"]
    == headers["REPORT_HARIAN_OUTLET_GPASLI.xlsx"][:70]
    + headers["REPORT_HARIAN_OUTLET_GPASLI.xlsx"][81:]
)
(ROOT / "Migration/output_checks.json").write_text(json.dumps(summary, indent=2))
print(json.dumps(summary, indent=2))
