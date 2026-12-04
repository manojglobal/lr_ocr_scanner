import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from main import (
    auto_detect_counter,
    auto_detect_department,
    _format_date_ddmmyyyy,
    map_to_gr_row,
    GR_BNF_49_HEADERS,
)

class TestFourRequirementsBackend(unittest.TestCase):
    def test_counter_name_origin_city_matching(self):
        # Exact branch / counter name matching from BookingCounterMast.xlsx
        self.assertEqual(auto_detect_counter(origin_city="Delhi"), "DELHI")
        self.assertEqual(auto_detect_counter(origin_city="Bangalore"), "BANG-01")
        self.assertEqual(auto_detect_counter(origin_city="Banglore"), "BANG-01")
        self.assertEqual(auto_detect_counter(origin_city="Belgaum"), "BEL")
        self.assertEqual(auto_detect_counter(origin_city="Indore"), "INDORE-1")
        self.assertEqual(auto_detect_counter(origin_city="Kolkata"), "KOL")
        self.assertEqual(auto_detect_counter(origin_city="Calcutta"), "KOL")
        self.assertEqual(auto_detect_counter(origin_city="Nagpur"), "1")
        self.assertEqual(auto_detect_counter(origin_city="Raipur"), "RAIPUR-01")
        self.assertEqual(auto_detect_counter(origin_city="Siliguri"), "SILIGURI-1")
        self.assertEqual(auto_detect_counter(origin_city="Mumbai"), "MUMBAI 01")
        self.assertEqual(auto_detect_counter(origin_city="Patiala"), "PATIALA")
        # No reliable match -> empty string (no hardcoded fallback or guessing)
        self.assertEqual(auto_detect_counter(origin_city="Pune"), "")
        self.assertEqual(auto_detect_counter(origin_city="RandomUnmappedCity"), "")
        self.assertEqual(auto_detect_counter(origin_city=""), "")
        self.assertEqual(auto_detect_counter(origin_city=None), "")

    def test_department_origin_city_matching(self):
        # Origin City driven matching from ManiFest.xlsx
        himalaya = "HIMALAYA WELLNESS COMPANY"
        self.assertEqual(auto_detect_department(origin_city="Siliguri", customer=himalaya), "HIMALAYA-SILIGURI")
        self.assertEqual(auto_detect_department(origin_city="Nagpur", customer=himalaya), "HIMALAYA-NAGPUR")
        self.assertEqual(auto_detect_department(origin_city="Bangalore", customer=himalaya), "HIMALAYA-BANGLORE")
        self.assertEqual(auto_detect_department(origin_city="Raipur", customer=himalaya), "HIMALAYA-RAIPUR")
        self.assertEqual(auto_detect_department(origin_city="Delhi", customer=himalaya), "HIMALAYA-DELHI")

        gold_plus = "GOLD PLUS FLOAT GLASS PRIVATE LIMITED"
        self.assertEqual(auto_detect_department(origin_city="Belgaum", customer=gold_plus), "GOLD PLUS-BELGUAM")
        self.assertEqual(auto_detect_department(origin_city="Belguam", customer=gold_plus), "GOLD PLUS-BELGUAM")

        patanjali = "PATANJALI PARIVAHAN PRIVATE LIMITED"
        self.assertEqual(auto_detect_department(origin_city="Hyderabad", customer=patanjali), "PATANJALI-HYDERABAD")
        self.assertEqual(auto_detect_department(origin_city="Karanpura", customer=patanjali), "PATAN-KARANPURA")

        # Unmatched or unknown -> strictly empty string
        self.assertEqual(auto_detect_department(origin_city="Pune", customer=himalaya), "")
        self.assertEqual(auto_detect_department(origin_city="Goa", customer=gold_plus), "")
        self.assertEqual(auto_detect_department(origin_city="", customer=himalaya), "")
        self.assertEqual(auto_detect_department(origin_city=None, customer=None), "")

    def test_date_format_dd_mm_yyyy(self):
        # Strict DD-MM-YYYY format tests
        self.assertEqual(_format_date_ddmmyyyy("12/10/2026"), "12-10-2026")
        self.assertEqual(_format_date_ddmmyyyy("12-10-2026"), "12-10-2026")
        self.assertEqual(_format_date_ddmmyyyy("2026-10-12"), "12-10-2026")
        self.assertEqual(_format_date_ddmmyyyy("12-OCT-2026"), "12-10-2026")
        self.assertEqual(_format_date_ddmmyyyy("05 Oct 26"), "05-10-2026")
        self.assertEqual(_format_date_ddmmyyyy("01/04/2025"), "01-04-2025")
        self.assertEqual(_format_date_ddmmyyyy("12/10/2026 11:59:00 PM"), "12-10-2026")
        self.assertEqual(_format_date_ddmmyyyy("2026-10-12T15:30:00"), "12-10-2026")
        self.assertEqual(_format_date_ddmmyyyy(""), "")
        self.assertEqual(_format_date_ddmmyyyy(None), "")

    def test_map_to_gr_row_origin_driven_counter_and_dept(self):
        # Scanned LR originating from Bangalore and destined to Siliguri
        data = {
            "grno": "12345",
            "grdt": "15/10/2026",
            "stockdt": "15/10/2026",
            "Customer Name *": "HIMALAYA WELLNESS COMPANY",
            "orgrefcode": "BANGLORE",
            "destrefcode": "SILIGURI",
            "Vehicle No *": "KA23B5235",
            "freight": "4500",
            "ewaybillno": "123456789012",
            "Valid Upto": "20/10/2026",
            "ewaybilldt": "15-10-2026",  # E-Way Bill Date
        }
        row = map_to_gr_row(data, GR_BNF_49_HEADERS)

        col_dict = {h: row[i] for i, h in enumerate(GR_BNF_49_HEADERS)}

        # Counter must match Origin City BANGLORE -> BANG-01
        self.assertEqual(col_dict["Countername"], "BANG-01")
        # Department must match Origin City BANGLORE -> HIMALAYA-BANGLORE (NOT HIMALAYA-SILIGURI!)
        self.assertEqual(col_dict["CustomerDepartment"], "HIMALAYA-BANGLORE")
        # Dates must be formatted as DD-MM-YYYY
        self.assertEqual(col_dict["GrDate"], "15-10-2026")
        self.assertEqual(col_dict["EwayBillDate"], "15-10-2026")
        self.assertEqual(col_dict["PickupPoint"], "BANGLORE")
        self.assertEqual(col_dict["DeliveryPoint"], "SILIGURI")
        self.assertEqual(col_dict["LoadingStartDate"], "15-10-2026")
        self.assertEqual(col_dict["ValidUpto"], "20-10-2026")

    def test_58_column_gtinfiniti_schema_and_field_overrides(self):
        import asyncio
        import io
        import re
        from datetime import time as dt_time
        import openpyxl
        import main
        import audit_snapshot

        # 1. Exact 58 columns matching docs/Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx
        tpl_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "docs",
            "Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx",
        )
        wb_tpl = openpyxl.load_workbook(tpl_path, read_only=True)
        ws_tpl = wb_tpl.active
        expected_headers = [cell.value for cell in next(ws_tpl.iter_rows(min_row=1, max_row=1))]
        wb_tpl.close()

        self.assertEqual(len(expected_headers), 58)
        self.assertEqual(expected_headers[52:], [
            "ExpectedDeliveryDate",
            "Reference",
            "ShipmentNo",
            "OrderNo",
            "OrderDate",
            "LoadingTime",
        ])
        self.assertEqual(expected_headers.count("LoadingStartDate"), 1)
        self.assertEqual(expected_headers.count("TransitDays"), 1)
        self.assertEqual(main.LR_FORMAT_58_HEADERS, expected_headers)
        self.assertEqual(GR_BNF_49_HEADERS, expected_headers)
        self.assertEqual(audit_snapshot.LR_FORMAT_58_HEADERS, expected_headers)

        # Verify web index.html BNF_49_COLUMNS array matches exact 58 headers too
        html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html")
        with open(html_path, encoding="utf-8") as f:
            html_txt = f.read()
        m = re.search(r"const BNF_49_COLUMNS = \[(.*?)\];", html_txt, re.S)
        self.assertIsNotNone(m)
        web_cols = re.findall(r"'([^']+)'", m.group(1))
        self.assertEqual(web_cols, expected_headers)

        # Verify /download-template serves Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx
        tpl_resp = main.download_excel_template()
        self.assertEqual(os.path.basename(str(tpl_resp.path)), "Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx")
        self.assertTrue(os.path.exists(str(tpl_resp.path)))

        # 2. Default behavior: PickupPoint = Origen, DeliveryPoint = Destination, EwayBillDate = GrDate
        doc_defaults = {
            "grno": "55112",
            "grdt": "18-11-2026",
            "Customer Name *": "HIMALAYA WELLNESS COMPANY",
            "Depatment Name": "HIMALAYA-KOL",
            "Counter": "KOL",
            "orgrefcode": "Kolkata",
            "destrefcode": "Guwahati",
            "freight  *": "6000",
            "ShipmentNo": "SHP-55112",
            "OrderNo": "ORD-7788",
            "OrderDate": "17/11/2026",
            "LoadingTime": "9:30",
        }
        canon_def = main.canonicalize_extracted_data(dict(doc_defaults))
        self.assertEqual(canon_def["PickupPoint"], "Kolkata")
        self.assertEqual(canon_def["DeliveryPoint"], "Guwahati")
        self.assertEqual(canon_def["EwayBillDate"], "18-11-2026")
        self.assertEqual(canon_def["LoadingStartDate"], "18-11-2026")
        self.assertEqual(canon_def["OrderDate"], "17-11-2026")
        self.assertEqual(canon_def["LoadingTime"], "09:30")
        row_def = map_to_gr_row(canon_def, main.LR_FORMAT_58_HEADERS, web_mode=True)
        dict_def = dict(zip(main.LR_FORMAT_58_HEADERS, row_def))
        self.assertEqual(dict_def["PickupPoint"], "Kolkata")
        self.assertEqual(dict_def["DeliveryPoint"], "Guwahati")
        self.assertEqual(dict_def["EwayBillDate"], "18-11-2026")
        self.assertEqual(dict_def["LoadingStartDate"], "18-11-2026")
        self.assertEqual(dict_def["ShipmentNo"], "SHP-55112")
        self.assertEqual(dict_def["OrderNo"], "ORD-7788")
        self.assertEqual(dict_def["OrderDate"], "17-11-2026")
        self.assertEqual(dict_def["LoadingTime"], "09:30")
        self.assertEqual(main._format_time_hhmm("09:30 AM"), "")

        # 2b. LoadingDate + TransitDays -> ExpectedDeliveryDate auto-calculation & manual overrides
        doc_calc = {
            "grno": "55113",
            "grdt": "10-10-2026",
            "LoadingStartDate": "12-10-2026",
            "_loading_date_manual": "true",
            "TransitDays": "5",
            "_transit_days_manual": "true",
            "ShipmentNo": "SHP-55113",
            "OrderNo": "ORD-55113",
            "OrderDate": "09-10-2026",
            "LoadingTime": "14:45",
            "Reference": "REF-99",
        }
        row_calc = map_to_gr_row(dict(doc_calc), main.LR_FORMAT_58_HEADERS, web_mode=True)
        dict_calc = dict(zip(main.LR_FORMAT_58_HEADERS, row_calc))
        self.assertEqual(dict_calc["TransitDays"], 5)
        self.assertEqual(dict_calc["ExpectedDeliveryDate"], "17-10-2026")
        self.assertEqual(dict_calc["Reference"], "REF-99")

        # Fallback base date to GrDate if LoadingDate unavailable, and preserve GrDate->ValidUpto TransitDays
        doc_ewb_fallback = {
            "grno": "55114",
            "grdt": "invalid-date",
            "Valid Upto": "18-10-2026",
        }
        row_ewb_fallback = dict(zip(main.LR_FORMAT_58_HEADERS, map_to_gr_row(doc_ewb_fallback, main.LR_FORMAT_58_HEADERS)))
        self.assertIn(row_ewb_fallback["LoadingStartDate"], ("", None))
        doc_ewb_base = {
            "grno": "55115",
            "grdt": "10-10-2026",
            "LoadingStartDate": "",
            "_loading_date_manual": "true",
            "Valid Upto": "18-10-2026",
        }
        dict_ewb_base = dict(zip(main.LR_FORMAT_58_HEADERS, map_to_gr_row(doc_ewb_base, main.LR_FORMAT_58_HEADERS)))
        self.assertIn(dict_ewb_base["LoadingStartDate"], ("", None))
        self.assertEqual(dict_ewb_base["TransitDays"], 8)
        self.assertEqual(dict_ewb_base["ExpectedDeliveryDate"], "18-10-2026")

        # Manual override on ExpectedDeliveryDate preserves value and does NOT overwrite TransitDays
        doc_manual_exp = {
            **doc_calc,
            "ExpectedDeliveryDate": "29-10-2026",
            "_expected_delivery_manual": "true",
        }
        dict_manual_exp = dict(zip(main.LR_FORMAT_58_HEADERS, map_to_gr_row(doc_manual_exp, main.LR_FORMAT_58_HEADERS)))
        self.assertEqual(dict_manual_exp["ExpectedDeliveryDate"], "29-10-2026")
        self.assertEqual(dict_manual_exp["TransitDays"], 5)

        # 3. Independent manual edits override defaults cleanly and export native EwayBillDate, OrderDate, ExpectedDeliveryDate & LoadingTime cells
        doc_custom = {
            **doc_defaults,
            "PickupPoint": "Kolkata Hub Gate 2",
            "DeliveryPoint": "Guwahati ICD Point",
            "ewaybilldt": "19-11-2026",
            "ExpectedDeliveryDate": "25-11-2026",
            "_expected_delivery_manual": "true",
            "Reference": "CUST-REF-7",
        }
        row_cust = map_to_gr_row(doc_custom, main.LR_FORMAT_58_HEADERS, web_mode=True)
        dict_cust = dict(zip(main.LR_FORMAT_58_HEADERS, row_cust))
        self.assertEqual(dict_cust["PickupPoint"], "Kolkata Hub Gate 2")
        self.assertEqual(dict_cust["DeliveryPoint"], "Guwahati ICD Point")
        self.assertEqual(dict_cust["EwayBillDate"], "19-11-2026")

        _, xls_bytes, _, _ = main._build_workbook_for_docs(
            [main.SingleDocumentExport(filename="t.pdf", document_title="Test", data=doc_custom)],
            format_type="gr_bnf_58",
            include_audit_meta=False,
            web_mode=True,
        )
        wb_out = openpyxl.load_workbook(io.BytesIO(xls_bytes))
        ws_out = wb_out["Sheet1"]
        out_headers = [ws_out.cell(1, c).value for c in range(1, ws_out.max_column + 1)]
        self.assertEqual(out_headers, expected_headers)
        ewb_cell = ws_out.cell(2, out_headers.index("EwayBillDate") + 1)
        self.assertTrue(ewb_cell.is_date)
        self.assertEqual(ewb_cell.number_format, "dd-mm-yyyy")
        self.assertEqual(ewb_cell.value.strftime("%d-%m-%Y"), "19-11-2026")
        ord_cell = ws_out.cell(2, out_headers.index("OrderDate") + 1)
        self.assertTrue(ord_cell.is_date)
        self.assertEqual(ord_cell.number_format, "dd-mm-yyyy")
        self.assertEqual(ord_cell.value.strftime("%d-%m-%Y"), "17-11-2026")
        exp_cell = ws_out.cell(2, out_headers.index("ExpectedDeliveryDate") + 1)
        self.assertTrue(exp_cell.is_date)
        self.assertEqual(exp_cell.number_format, "dd-mm-yyyy")
        self.assertEqual(exp_cell.value.strftime("%d-%m-%Y"), "25-11-2026")
        lt_cell = ws_out.cell(2, out_headers.index("LoadingTime") + 1)
        self.assertEqual(lt_cell.value, dt_time(9, 30))
        self.assertEqual(lt_cell.number_format, "hh:mm")
        wb_out.close()

        # 4. Audit snapshot helper resolves new columns cleanly
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "PickupPoint"), "Kolkata Hub Gate 2")
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "DeliveryPoint"), "Guwahati ICD Point")
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "EwayBillDate"), "19-11-2026")
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "Reference"), "CUST-REF-7")
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "ShipmentNo"), "SHP-55112")
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "OrderNo"), "ORD-7788")
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "OrderDate"), "17-11-2026")
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "LoadingTime"), "09:30")
        self.assertEqual(audit_snapshot._format_snapshot_time("09:30 AM"), "")
        self.assertEqual(audit_snapshot._get_val_from_dict(doc_custom, "ExpectedDeliveryDate"), "25-11-2026")

if __name__ == "__main__":
    unittest.main()
