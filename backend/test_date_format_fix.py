import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import io
import re
import zipfile
from datetime import datetime, time as dt_time
import openpyxl
import main

def test_full_date_formatting():
    # Construct a test document with diverse date formats
    doc = main.SingleDocumentExport(
        filename="test_lr.pdf",
        document_title="Test LR Title",
        data={
            "grno": "778899",
            "grdt": "16-09-2025",
            "stockdt": "16-09-2025",
            "Customer Name *": "XYZ Logistics",
            "Depatment Name": "",
            "Counter name": "",
            "cngr *": "Consignor Ltd",
            "cnge *": "Consignee Pvt",
            "cngrgstno *": "07AAAAA0000A1Z5",
            "cngegstno *": "07BBBBB0000B1Z6",
            "freight  *": "5000",
            "Loading Start date *": "16-09-2025",
            "LoadingTime": "14:30",
            "ShipmentNo": "SHP-1001",
            "OrderNo": "ORD-9001",
            "OrderDate": "15-09-2025",
            "ExpectedDeliveryDate": "20-09-2025",
            "Valid Up to *": "27-09-2026",
            "Valid Upto": "27-09-2026",
            "invoiedt": "16-09-2025"
        }
    )

    wb, file_bytes, filename, export_id = main._build_workbook_for_docs(
        [doc],
        format_type="gr_bnf_58",
        include_audit_meta=False
    )

    # 1. Verify zip contents
    zf = zipfile.ZipFile(io.BytesIO(file_bytes))
    styles_xml = zf.read("xl/styles.xml").decode("utf-8")
    sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")

    print("=== STYLES XML CHECK ===")
    assert 'applyNumberFormat="1"' in styles_xml, "applyNumberFormat='1' must be present in styles.xml"
    print("Found applyNumberFormat='1' in styles.xml!")

    # 2. Check each <xf> that has numFmtId != 0 has applyNumberFormat="1"
    for m in re.finditer(r'<xf\b[^>]*>', styles_xml):
        xf_tag = m.group(0)
        num_fmt = re.search(r'numFmtId="([^"]+)"', xf_tag)
        if num_fmt and num_fmt.group(1) not in ("0", ""):
            assert 'applyNumberFormat="1"' in xf_tag, f"Missing applyNumberFormat='1' in {xf_tag}"
    print("All non-zero numFmtId xf entries have applyNumberFormat='1'!")

    # 3. Verify openpyxl can load the workbook and cells have native datetime and is_date == True
    wb_read = openpyxl.load_workbook(io.BytesIO(file_bytes))
    ws_read = wb_read.active

    # Find the date columns in row 1
    headers = [ws_read.cell(1, col).value for col in range(1, ws_read.max_column + 1)]
    date_cols = []
    for col_idx, h in enumerate(headers, start=1):
        clean_h = re.sub(r'[^a-zA-Z0-9]', '', str(h or '')).lower()
        if clean_h in main.DATE_COLUMN_KEYS:
            date_cols.append((col_idx, h))

    print(f"Found {len(date_cols)} date columns in 58-col BNF format:")
    assert len(date_cols) == 8, f"Expected 8 date columns (including OrderDate and ExpectedDeliveryDate), got {len(date_cols)}: {date_cols}"
    for col_idx, h in date_cols:
        cell = ws_read.cell(2, col_idx)
        print(f"  Col {col_idx} ({h}): val={cell.value!r}, type={type(cell.value)}, is_date={cell.is_date}, num_fmt={cell.number_format}")
        assert cell.is_date is True, f"Cell at col {col_idx} ({h}) must have is_date == True"
        assert isinstance(cell.value, (datetime, )), f"Cell value must be datetime, got {type(cell.value)}"
        assert cell.number_format == 'dd-mm-yyyy', f"Expected number_format 'dd-mm-yyyy', got {cell.number_format}"

    # Verify native Excel time cell for LoadingTime
    loading_time_col = headers.index("LoadingTime") + 1
    lt_cell = ws_read.cell(2, loading_time_col)
    assert isinstance(lt_cell.value, dt_time), f"LoadingTime must be native time, got {type(lt_cell.value)}"
    assert lt_cell.value == dt_time(14, 30), f"Expected 14:30, got {lt_cell.value}"
    assert lt_cell.number_format == 'hh:mm AM/PM', f"Expected 'hh:mm AM/PM', got {lt_cell.number_format}"

    # Verify exact dates:
    # GrDate (Col 3 / C) and EwayBillDate (Col 47 / AU) should default to 2025-09-16
    # DrivingValidUpto (Col 26 / Z) should be 2026-09-27
    grdate_cell = ws_read.cell(2, headers.index("GrDate") + 1)
    assert grdate_cell.value.year == 2025
    assert grdate_cell.value.month == 9
    assert grdate_cell.value.day == 16

    ewaybilldt_cell = ws_read.cell(2, headers.index("EwayBillDate") + 1)
    assert ewaybilldt_cell.value.year == 2025
    assert ewaybilldt_cell.value.month == 9
    assert ewaybilldt_cell.value.day == 16

    validupto_cell = ws_read.cell(2, headers.index("DrivingValidUpto") + 1)
    assert validupto_cell.value.year == 2026
    assert validupto_cell.value.month == 9
    assert validupto_cell.value.day == 27

    print("ALL ASSERTIONS PASSED! Date formatting is 100% correct and verified.")

if __name__ == "__main__":
    test_full_date_formatting()
