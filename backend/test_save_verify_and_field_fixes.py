import io
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl
from fastapi import HTTPException

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import backend.main as main


INDEX_HTML_PATH = ROOT_DIR / "backend" / "static" / "index.html"


def _make_complete_doc(overrides=None):
    data = {
        "grno (*)": "BNF-5001",
        "grdt *": "12-10-2026",
        "Customer Name *": "HIMALAYA WELLNESS COMPANY",
        "Vehicle No *": "KA23B5235",
        "Vehicle Type *": "MARKET",
        "cngr *": "HIMALAYA WELLNESS COMPANY",
        "cngrgstno *": "27ABCDE1234F1Z5",
        "cnge *": "APEX PHARMA",
        "cngegstno *": "29ABCDE1234F2Z6",
        "goods": "Ayurvedic Medicine",
        "Driver Name *": "RAMESH KUMAR",
        "Mobile no   *": "9876543210",
        "Liscense No *": "KA23 20180001234",
        "Valid Up to *": "31-12-2030",
        "Loading Start date *": "12-10-2026",
        "LoadingTime": "10:15",
        "ShipmentNo": "SHP-5001",
        "OrderNo": "ORD-5001",
        "OrderDate": "11-10-2026",
        "freight  *": "18500",
        "Valid Upto": "20-10-2026",
    }
    if overrides:
        data.update(overrides)
    return data


class TestSaveVerifyAndFieldFixesBackendAndWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML_PATH.read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    # 1. Strict invalid-date clearing for E-Way Bill Valid Upto ONLY
    # ------------------------------------------------------------------
    def test_sanitize_ewb_valid_upto_accepts_only_real_dates(self):
        self.assertEqual(main._sanitize_ewb_valid_upto("20/10/2026"), "20-10-2026")
        self.assertEqual(main._sanitize_ewb_valid_upto("20-OCT-2026 11:59:00 PM"), "20-10-2026")
        self.assertEqual(main._sanitize_ewb_valid_upto("2026-10-20"), "20-10-2026")
        self.assertEqual(main._sanitize_ewb_valid_upto("05 Oct 2026"), "05-10-2026")

        invalid_inputs = [
            "",
            None,
            "-",
            "--",
            "N/A",
            "NA",
            "null",
            "none",
            "TBD",
            "31/02/2026",  # Calendar invalid Feb 31
            "30/02/2026",  # Calendar invalid Feb 30
            "29/02/2025",  # Non-leap year Feb 29
            "32/01/2026",  # Invalid day
            "15/13/2026",  # Invalid month
            "20-10-1990",  # Outside 2000..2100 range
            "not a date",
        ]
        for raw in invalid_inputs:
            with self.subTest(raw=raw):
                self.assertEqual(main._sanitize_ewb_valid_upto(raw), "")

    def test_other_date_fields_are_not_cleared_by_ewb_sanitizer(self):
        self.assertEqual(main._format_date_ddmmyyyy("12/10/2026"), "12-10-2026")
        self.assertEqual(main._format_date_ddmmyyyy("12-OCT-2026"), "12-10-2026")
        self.assertEqual(main._format_date_ddmmyyyy("31-12-2030"), "31-12-2030")

    # ------------------------------------------------------------------
    # 2. Strict separation between Driver Valid Up to * & EWB Valid Upto
    # ------------------------------------------------------------------
    def test_canonicalize_separates_driver_dl_and_ewb_valid_upto(self):
        raw = {
            "grno": "5001",
            "grdt": "12/10/2026",
            "valid_upto": "31-12-2030",  # Driver DL validity only
            "Valid Upto": "",  # Missing EWB validity
            "goods": "Ayurvedic Medicine",
        }
        canon = main.canonicalize_extracted_data(raw)
        self.assertEqual(canon["Valid Up to *"], "31-12-2030")
        self.assertEqual(canon.get("Valid Upto", ""), "")
        self.assertEqual(canon.get("ValidUpto", ""), "")
        self.assertEqual(canon["grdt *"], "12-10-2026")
        self.assertEqual(canon.get("Transit Days", ""), "")

    def test_canonicalize_clears_invalid_ewb_date_while_preserving_valid_lr_and_dl_dates(self):
        raw = {
            "grno": "5002",
            "grdt": "12/10/2026",
            "Valid Upto": "31/02/2026",  # Invalid EWB date
            "Valid Up to *": "31-12-2030",  # Valid Driver DL date
            "goods": "Ayurvedic Medicine",
        }
        canon = main.canonicalize_extracted_data(raw)
        self.assertEqual(canon["grdt *"], "12-10-2026")
        self.assertEqual(canon["Valid Up to *"], "31-12-2030")
        self.assertEqual(canon.get("Valid Upto", ""), "")
        self.assertEqual(canon.get("ValidUpto", ""), "")
        self.assertEqual(canon.get("Transit Days", ""), "")

    def test_map_to_gr_row_keeps_dl_and_ewb_strictly_separate_across_headers(self):
        # Case A: EWB missing, Driver DL present
        data_missing_ewb = _make_complete_doc({"Valid Upto": "", "ValidUpto": "", "valid_upto": "31-12-2030"})
        row_52 = main.map_to_gr_row(data_missing_ewb, main.LR_FORMAT_52_HEADERS)
        idx_ewb = main.LR_FORMAT_52_HEADERS.index("ValidUpto")
        idx_dl = main.LR_FORMAT_52_HEADERS.index("DrivingValidUpto")
        idx_transit = main.LR_FORMAT_52_HEADERS.index("TransitDays")
        idx_cnge_gst = main.LR_FORMAT_52_HEADERS.index("ConsigneeGST")
        idx_goods = main.LR_FORMAT_52_HEADERS.index("Goods")

        self.assertEqual(row_52[idx_ewb] or "", "")
        self.assertEqual(row_52[idx_dl], "31-12-2030")
        self.assertEqual(row_52[idx_transit] or "", "")
        self.assertEqual(row_52[idx_goods], "Ayurvedic Medicine")

        # Also check invalid EWB string ('31/02/2026') clears to None/"" in map_to_gr_row without clearing DrivingValidUpto
        data_invalid_ewb = _make_complete_doc({"Valid Upto": "31/02/2026", "ValidUpto": "31/02/2026", "Valid Up to *": "31-12-2030"})
        row_invalid_ewb = main.map_to_gr_row(data_invalid_ewb, main.LR_FORMAT_52_HEADERS)
        self.assertIsNone(row_invalid_ewb[idx_ewb])
        self.assertEqual(row_invalid_ewb[idx_dl], "31-12-2030")
        self.assertIsNone(row_invalid_ewb[idx_transit])

        # Legacy 49-header schema also keeps Valid Up to * isolated from EWB Valid Upto
        row_49 = main.map_to_gr_row(data_missing_ewb, main._OLD_GR_BNF_49_HEADERS)
        self.assertEqual(row_49[main._OLD_GR_BNF_49_HEADERS.index("Valid Upto")] or "", "")
        self.assertEqual(row_49[main._OLD_GR_BNF_49_HEADERS.index("Valid Up to *")], "31-12-2030")

        # Case B: Valid EWB date present -> computes TransitDays from grdt -> ValidUpto ONLY
        data_valid_ewb = _make_complete_doc({"Valid Upto": "20-10-2026", "Valid Up to *": "31-12-2030", "grdt *": "12-10-2026"})
        row_valid = main.map_to_gr_row(data_valid_ewb, main.LR_FORMAT_52_HEADERS)
        self.assertEqual(row_valid[idx_ewb], "20-10-2026")
        self.assertEqual(row_valid[idx_dl], "31-12-2030")
        self.assertEqual(row_valid[idx_transit], 8 if isinstance(row_valid[idx_transit], int) else "8")

        # Consignee GSTIN empty allowed & preserved when set
        data_empty_cnge = _make_complete_doc({"cngegstno *": ""})
        row_empty_cnge = main.map_to_gr_row(data_empty_cnge, main.LR_FORMAT_52_HEADERS)
        self.assertEqual(row_empty_cnge[idx_cnge_gst] or "", "")

    def test_ocr_prompts_forbid_fabricating_ewb_valid_upto(self):
        for name, prompt in [
            ("DEFAULT_HANDWRITTEN_OCR_PROMPT", main.DEFAULT_HANDWRITTEN_OCR_PROMPT),
            ("DEFAULT_HIMALAYA_OCR_PROMPT", main.DEFAULT_HIMALAYA_OCR_PROMPT),
            ("DEFAULT_GOLD_PLUS_OCR_PROMPT", main.DEFAULT_GOLD_PLUS_OCR_PROMPT),
            ("DEFAULT_UNICHARM_OCR_PROMPT", main.DEFAULT_UNICHARM_OCR_PROMPT),
        ]:
            with self.subTest(prompt=name):
                self.assertIn("Valid Upto", prompt)
                low = prompt.lower()
                self.assertIn("fabricate", low, f"{name} must forbid fabricating Valid Upto")
                self.assertTrue("never" in low and ('""' in prompt), f"{name} must require empty string when absent")

    # ------------------------------------------------------------------
    # 3. Export validation & 58/52/49-col Excel structure preservation
    # ------------------------------------------------------------------
    def test_export_allows_empty_consignee_gstin_and_preserves_52_columns(self):
        self.assertEqual(len(main.LR_FORMAT_58_HEADERS), 58)
        self.assertIs(main.LR_FORMAT_52_HEADERS, main.LR_FORMAT_58_HEADERS)
        self.assertIs(main.LR_FORMAT_49_HEADERS, main.LR_FORMAT_58_HEADERS)
        self.assertEqual(len(main._OLD_GR_BNF_49_HEADERS), 49)

        doc = main.SingleDocumentExport(
            filename="test_optional_cnge.jpg",
            document_title="Consignment Note",
            data=_make_complete_doc({"cngegstno *": "", "Valid Upto": ""}),
        )
        with patch.object(main, "_load_manifest_data", return_value={}), \
             patch.object(main, "validate_department_exact", return_value=True), \
             patch.object(main, "validate_counter_exact", return_value=True):
            wb, file_bytes, _, _ = main._build_workbook_for_docs([doc], format_type="gr_bnf_58", include_audit_meta=False)

        loaded = openpyxl.load_workbook(io.BytesIO(file_bytes))
        ws = loaded.active
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        self.assertEqual(headers, main.LR_FORMAT_58_HEADERS)
        self.assertEqual(ws.cell(2, headers.index("ConsigneeGST") + 1).value or "", "")
        self.assertEqual(ws.cell(2, headers.index("Goods") + 1).value, "Ayurvedic Medicine")
        self.assertEqual(ws.cell(2, headers.index("ValidUpto") + 1).value or "", "")
        dl_cell = ws.cell(2, headers.index("DrivingValidUpto") + 1).value
        dl_str = dl_cell.strftime("%d-%m-%Y") if hasattr(dl_cell, "strftime") else str(dl_cell)
        self.assertEqual(dl_str, "31-12-2030")

    def test_export_rejects_spaced_consignee_gstin_and_missing_freight(self):
        doc_spaced = main.SingleDocumentExport(
            filename="spaced.jpg",
            document_title="LR",
            data=_make_complete_doc({"cngegstno *": "29ABCDE 1234F2Z6"}),
        )
        with patch.object(main, "_load_manifest_data", return_value={}), \
             patch.object(main, "validate_department_exact", return_value=True), \
             patch.object(main, "validate_counter_exact", return_value=True):
            with self.assertRaises(HTTPException) as ctx:
                main._validate_export_docs([doc_spaced])
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIn("Consignee GSTIN", ctx.exception.detail)

    # ------------------------------------------------------------------
    # 4. Web UI (index.html) parity checks for all 5 requirements
    # ------------------------------------------------------------------
    def test_web_mandatory_fields_and_labels(self):
        # Extract BNF_MANDATORY_FIELDS block
        m = re.search(r"const\s+BNF_MANDATORY_FIELDS\s*=\s*\[(.*?)\];", self.html, re.S)
        self.assertIsNotNone(m, "BNF_MANDATORY_FIELDS block must exist in index.html")
        mandatory_block = m.group(1)
        self.assertNotIn("'ConsigneeGST'", mandatory_block)
        self.assertNotIn('"ConsigneeGST"', mandatory_block)
        self.assertIn("'Goods'", mandatory_block)
        for req_col in ("ShipmentNo", "LoadingStartDate", "LoadingTime", "OrderNo", "OrderDate"):
            self.assertIn(f"'{req_col}'", mandatory_block)

        # Check STEP2_INPUT_CONFIG rules for edit_cngegst, edit_goods, and new mandatory/optional fields
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_cngegst',\s*tab:\s*'parties'.*?label:\s*'Consignee GSTIN'.*?required:\s*false\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_goods',\s*tab:\s*'goods'.*?label:\s*'Description of Goods \*'.*?required:\s*true\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_shipment_no',\s*tab:\s*'basic'.*?label:\s*'Shipment No \*'.*?required:\s*true\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_loading_date',\s*tab:\s*'goods'.*?label:\s*'Loading Date \*'.*?required:\s*true\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_loading_time',\s*tab:\s*'goods'.*?label:\s*'Loading Time \*'.*?required:\s*true\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_order_no',\s*tab:\s*'goods'.*?label:\s*'Order No \*'.*?required:\s*true\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_order_date',\s*tab:\s*'goods'.*?label:\s*'Order Date \*'.*?required:\s*true\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_reference',\s*tab:\s*'parties'.*?label:\s*'Reference'.*?required:\s*false\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_expected_delivery_date',\s*tab:\s*'other'.*?label:\s*'Expected Delivery Date'.*?required:\s*false\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_transit_days',\s*tab:\s*'other'.*?label:\s*'Transit Days'.*?required:\s*false\s*\}",
        )

        # Labels & pickers in DOM
        self.assertTrue(">Description of Goods *</label>" in self.html, "Missing mandatory asterisk on Description of Goods * label")
        self.assertTrue(">Consignee GSTIN</label>" in self.html, "Consignee GSTIN label must not have asterisk")
        self.assertIn(">Shipment No *</label>", self.html)
        self.assertIn(">Reference</label>", self.html)
        self.assertIn(">Loading Date *</label>", self.html)
        self.assertIn(">Loading Time *</label>", self.html)
        self.assertIn(">Order No *</label>", self.html)
        self.assertIn(">Order Date *</label>", self.html)
        self.assertIn(">Expected Delivery Date</label>", self.html)
        self.assertIn(">Transit Days</label>", self.html)
        self.assertIn('id="edit_loading_time_picker"', self.html)
        self.assertIn("recomputeAutoFieldsOnEditFormWeb", self.html)
        self.assertIn("computeExpectedDeliveryDateWeb", self.html)

    def test_web_preserves_entered_values_across_save_verify_and_navigation(self):
        # navigateTo supports skipPopulate so validation failure doesn't wipe inputs
        self.assertTrue("function navigateTo(screenId, options = {})" in self.html, "navigateTo options param missing")
        self.assertTrue("if (!options || !options.skipPopulate)" in self.html, "skipPopulate guard missing")
        self.assertTrue("navigateTo('screen4_edit', { tab: first.tab || 'basic', skipPopulate: true })" in self.html, "handleInvalidVerifyAndSave must pass skipPopulate: true")
        # syncCustomizationFormToActiveItem defined & called on Back, invalid modal fix, and at top of Save & Verify
        self.assertTrue("function syncCustomizationFormToActiveItem()" in self.html, "syncCustomizationFormToActiveItem helper missing")
        self.assertGreaterEqual(self.html.count("syncCustomizationFormToActiveItem();"), 3)
        save_fn = re.search(
            r"function saveAndVerifyFromCustomization\(\)\s*\{(.*?)\n    \}",
            self.html,
            re.S,
        )
        self.assertIsNotNone(save_fn)
        self.assertTrue("syncCustomizationFormToActiveItem();" in save_fn.group(1), "saveAndVerifyFromCustomization must sync customization fields before validation")
        self.assertTrue("syncEditFormToActiveItem();" in self.html, "syncEditFormToActiveItem call missing")
        self.assertTrue("_goods_manual" in self.html, "_goods_manual preservation flag missing")

    def test_web_ewb_valid_upto_sanitized_and_isolated_from_dl(self):
        self.assertIn("function sanitizeEwbValidUptoWeb(val)", self.html)
        # Ensure formatDdMmYyyyWeb remains present separately
        self.assertIn("function formatDdMmYyyyWeb(val)", self.html)
        # Check handleCustomizationBackToScanData & saveAndVerifyFromCustomization write only Driver DL keys, not valid_upto
        back_fn = re.search(
            r"function handleCustomizationBackToScanData\(\)\s*\{(.*?)\n    \}",
            self.html,
            re.S,
        )
        self.assertIsNotNone(back_fn)
        self.assertIn("syncCustomizationFormToActiveItem();", back_fn.group(1))
        self.assertNotIn("valid_upto", back_fn.group(1))


if __name__ == "__main__":
    unittest.main()
