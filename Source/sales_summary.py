"""Summarize the published snapshot of each period, including signed returns."""
import base64
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill


def sales_summary(cursor, data):
    year = int(data["year"])
    month = int(data["month"])  # Zero selects the full year.
    if not 1900 <= year <= 9999 or not 0 <= month <= 12:
        raise ValueError("Periksa tahun dan bulan laporan.")
    period = f"{year}-{month:02d}" if month else str(year)
    # A single statement gives every breakdown the same publication snapshot.
    sql = """SELECT p.bulan,r.run_id,r.tanggal_faktur,r.comid,r.disid,r.distributor,
                    r.nomor_faktur,r.proid,r.product,r.TPID,r.TP,r.outid,r.outlet,r.quantity,r.`value`,r.diskon,r.value_net
             FROM pj_report_periods p LEFT JOIN pj_sales_result r
             ON r.run_id=p.run_id COLLATE utf8mb4_unicode_ci
             WHERE p.tahun=? AND (?=0 OR p.bulan=?) ORDER BY p.bulan,r.tanggal_faktur"""
    records = cursor.execute(sql, year, month, month).fetchall()
    if data.get("performance") is True:
        return performance_summary(records, period, data.get("excel"))
    groups = {"Per hari" if month else "Per bulan": {}, "Produk": {}, "Cabang": {}, "Total": {}}
    published = set()
    for m, run, day, company, branch, partner, invoice, product, name, *extra in records:
        amounts = extra[-4:]
        published.add(m)
        if not run:
            continue
        date_label = str(day)[:10] if day else "Tanpa tanggal"
        labels = (date_label if month else f"{year}-{m:02d}",
                  f"{product} / {name or 'Tanpa nama'}",
                  f"{company}/{branch} / {partner or 'Tanpa cabang'}", period)
        for group, label in zip(groups.values(), labels):
            invoices, totals = group.setdefault(label, (set(), [Decimal(0)] * 4))
            if invoice:
                invoices.add((m, company, branch, invoice))
            for i, amount in enumerate(amounts):
                totals[i] += amount or 0
    if not published:
        raise ValueError("Belum ada laporan terbit untuk periode ini.")
    if not groups["Total"]:
        raise ValueError("Laporan terbit untuk periode ini tidak memiliki transaksi.")
    tables = {}
    for title, group in groups.items():
        rows = [[key, len(invoices), *sums] for key, (invoices, sums) in group.items()]
        if title in ("Produk", "Cabang"):
            rows.sort(key=lambda row: row[-1], reverse=True)
        tables[title] = rows
    result = {"period": period, "months": sorted(published), "tables": tables,
              "columns": ["Faktur", "Kuantitas", "Bruto", "Diskon", "Neto"]}
    if data.get("excel"):
        return download_summary(result)
    return result


def performance_summary(records, period, excel):
    """Use the TP on each published allocation, including manual Panel splits."""
    if not records:
        raise ValueError("Belum ada laporan terbit untuk periode ini.")
    groups = {"Salesperson": {}, "Outlet": {}, "Total": {}}
    for m, run, day, company, branch, partner, invoice, product, name, tp, salesperson, outlet, customer, *amounts in records:
        if not run:
            continue
        # Outlet IDs are unique within a company. A renamed outlet or TP keeps
        # one annual row, labelled with the latest published name.
        outlet_key = (company, outlet) if outlet else None
        tp_key = tp or None
        entries = (
            ("Salesperson", tp_key, f"{tp} / {salesperson or 'Tanpa nama'}" if tp else "Belum ada TP", outlet_key),
            ("Outlet", outlet_key, f"{company}/{outlet} / {customer or 'Tanpa nama'}" if outlet else "Tanpa outlet", tp_key),
            ("Total", period, period, None),
        )
        for title, key, label, counterpart in entries:
            group = groups[title]
            if key not in group:
                group[key] = {"invoices": set(), "products": set(), "contacts": set(),
                              "sums": [Decimal(0)] * 4}
            item = group[key]
            item["label"] = label
            if invoice:
                item["invoices"].add((m, company, branch, invoice))
            if product:
                item["products"].add(product)
            if counterpart is not None:
                item["contacts"].add(counterpart)
            for i, value in enumerate(amounts):
                item["sums"][i] += value or 0

    if not groups["Total"]:
        raise ValueError("Laporan terbit untuk periode ini tidak memiliki transaksi.")
    columns = ["Faktur", "Kuantitas", "Bruto", "Diskon", "Neto"]
    tables = {}
    for title, group in groups.items():
        rows = []
        for item in group.values():
            count = len(item["invoices"])
            net = item["sums"][-1]
            row = [item["label"], count, *item["sums"]]
            if title != "Total":
                row.extend([len(item["contacts"]), len(item["products"]),
                            round(net / count, 2) if count else None])
            rows.append(row)
        tables[title] = sorted(rows, key=lambda row: (-row[5], row[0]))
    result = {"period": period, "months": sorted({row[0] for row in records}),
              "tables": tables, "columns": columns, "headers": {
                  "Salesperson": ["TPID / Salesperson", *columns, "Outlet", "Produk", "Neto/faktur"],
                  "Outlet": ["Perusahaan/ID / Outlet", *columns, "TP", "Produk", "Neto/faktur"],
              }}
    if excel:
        return download_summary(result)
    return result


def download_summary(result):
    book = Workbook()
    book.remove(book.active)
    for label in ("Total", *[k for k in result["tables"] if k != "Total"]):
        sheet = book.create_sheet(label)
        default_header = ["Periode" if label == "Total" else label, *result["columns"]]
        sheet.append(result.get("headers", {}).get(label, default_header))
        for row in result["tables"][label]:
            sheet.append(row)
            sheet.cell(sheet.max_row, 1).data_type = "s"
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="12675E")
            sheet.column_dimensions[cell.column_letter].width = 52 if cell.column == 1 else 21
        for row in sheet.iter_rows(min_row=2, min_col=2):
            for cell in row:
                cell.number_format = "#,##0" if cell.column in (2, 7, 8) else "#,##0.00"
        if label == "Total":
            sheet.append([])
            sheet.append(["Bulan terbit", ", ".join(map(str, result["months"]))])
    stream = BytesIO()
    book.save(stream)
    prefix = "Kinerja_" if "headers" in result else "Ringkasan_"
    return {"filename": prefix + result["period"] + ".xlsx",
            "content": base64.b64encode(stream.getvalue()).decode("ascii")}

