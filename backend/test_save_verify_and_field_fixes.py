import io
import json
import os
import re
import shutil
import subprocess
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
        self.assertNotIn("'OrderNo'", mandatory_block)
        self.assertNotIn('"OrderNo"', mandatory_block)
        self.assertNotIn("'OrderDate'", mandatory_block)
        self.assertNotIn('"OrderDate"', mandatory_block)
        self.assertIn("'Goods'", mandatory_block)
        for req_col in ("ShipmentNo", "LoadingStartDate", "LoadingTime"):
            self.assertIn(f"'{req_col}'", mandatory_block)

        # Check STEP2_INPUT_CONFIG rules for edit_cngegst, edit_goods, ShipmentNo in parties, mandatory Loading Date/Time, and optional Order No/Date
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
            r"\{\s*id:\s*'edit_shipment_no',\s*tab:\s*'parties',\s*tabLabel:\s*'Consignor / Consignee',\s*label:\s*'Shipment No \*',\s*required:\s*true\s*\}",
        )
        self.assertNotRegex(
            self.html,
            r"id:\s*'edit_shipment_no',\s*tab:\s*'basic'",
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
            r"\{\s*id:\s*'edit_order_no',\s*tab:\s*'goods'.*?label:\s*'Order No'.*?required:\s*false\s*\}",
        )
        self.assertRegex(
            self.html,
            r"\{\s*id:\s*'edit_order_date',\s*tab:\s*'goods'.*?label:\s*'Order Date'.*?required:\s*false\s*\}",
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

        # DOM placement & labels: Shipment No * moved once from tabContent_basic -> tabContent_parties
        basic_match = re.search(r'<div id="tabContent_basic"(.*?)<!-- TAB 2: CONSIGNOR / CONSIGNEE -->', self.html, re.S)
        parties_match = re.search(r'<div id="tabContent_parties"(.*?)<!-- TAB 3: CARGO DETAILS -->', self.html, re.S)
        goods_match = re.search(r'<div id="tabContent_goods"(.*?)<!-- TAB 4: OTHER DETAILS', self.html, re.S)
        self.assertIsNotNone(basic_match)
        self.assertIsNotNone(parties_match)
        self.assertIsNotNone(goods_match)
        self.assertNotIn('id="edit_shipment_no"', basic_match.group(1))
        self.assertIn('id="edit_shipment_no"', parties_match.group(1))
        self.assertEqual(self.html.count('id="edit_shipment_no"'), 1)
        self.assertIn('id="edit_order_no"', goods_match.group(1))
        self.assertIn('id="edit_order_date"', goods_match.group(1))

        # Labels & pickers in DOM
        self.assertTrue(">Description of Goods *</label>" in self.html, "Missing mandatory asterisk on Description of Goods * label")
        self.assertTrue(">Consignee GSTIN</label>" in self.html, "Consignee GSTIN label must not have asterisk")
        self.assertIn(">Shipment No *</label>", self.html)
        self.assertIn(">Reference</label>", self.html)
        self.assertIn(">Loading Date *</label>", self.html)
        self.assertIn(">Loading Time *</label>", self.html)
        self.assertIn(">Order No</label>", self.html)
        self.assertIn(">Order Date</label>", self.html)
        self.assertNotIn(">Order No *</label>", self.html)
        self.assertNotIn(">Order Date *</label>", self.html)
        self.assertIn('id="edit_loading_date_picker"', self.html)
        self.assertNotIn('id="edit_loading_time_picker"', self.html)
        self.assertIn('id="edit_loading_time_picker_btn"', self.html)
        self.assertIn('id="edit_loading_time" placeholder="HH:MM"', self.html)
        self.assertIn('id="loading_time_picker_popup"', self.html)
        self.assertIn('id="ltp_hour"', self.html)
        self.assertIn('id="ltp_minute"', self.html)
        self.assertIn('id="ltp_preview"', self.html)
        self.assertNotIn('id="ltp_period"', self.html)
        self.assertIn('id="ltp_cancel_btn"', self.html)
        self.assertIn('id="ltp_save_btn"', self.html)
        self.assertNotIn('id="ltp_done_btn"', self.html)
        self.assertNotIn("hh:mm AM/PM", self.html)
        self.assertNotIn("HH:MM AM/PM", self.html)
        self.assertIn("z: 'hh:mm'", self.html)
        self.assertIn('id="edit_order_date_picker"', self.html)
        self.assertIn("if (!cfg || !cfg.required) return false;", self.html)
        self.assertIn("recomputeAutoFieldsOnEditFormWeb", self.html)
        self.assertIn("computeExpectedDeliveryDateWeb", self.html)

        # Verify 58-column header positions: H(7)=TransitDays, AA(26)=LoadingStartDate, BA-BF(52-57)=ExpectedDeliveryDate..LoadingTime
        self.assertEqual(main.LR_FORMAT_58_HEADERS.index("TransitDays"), 7)
        self.assertEqual(main.LR_FORMAT_58_HEADERS.index("LoadingStartDate"), 26)
        self.assertEqual(main.LR_FORMAT_58_HEADERS.index("ExpectedDeliveryDate"), 52)
        self.assertEqual(main.LR_FORMAT_58_HEADERS.index("Reference"), 53)
        self.assertEqual(main.LR_FORMAT_58_HEADERS.index("ShipmentNo"), 54)
        self.assertEqual(main.LR_FORMAT_58_HEADERS.index("OrderNo"), 55)
        self.assertEqual(main.LR_FORMAT_58_HEADERS.index("OrderDate"), 56)
        self.assertEqual(main.LR_FORMAT_58_HEADERS.index("LoadingTime"), 57)

        # Empty optional OrderNo & OrderDate map cleanly to blank export cells without duplicating columns
        doc_opt_orders = _make_complete_doc({"OrderNo": "", "OrderDate": ""})
        row_opt = main.map_to_gr_row(doc_opt_orders, main.LR_FORMAT_58_HEADERS)
        self.assertEqual(len(row_opt), 58)
        self.assertIsNone(row_opt[55])
        self.assertIsNone(row_opt[56])
        self.assertEqual(row_opt[54], "SHP-5001")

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

    def test_web_validation_runtime_behavior(self):
        if not shutil.which("node"):
            self.skipTest("Node.js not installed")

        js_driver = r"""
const vm = require('vm');
const fs = require('fs');
const html = fs.readFileSync(process.argv[1], 'utf8');

function sliceBetween(startText, endText) {
  const s = html.indexOf(startText);
  const e = html.indexOf(endText, s);
  if (s === -1 || e === -1) throw new Error('Missing JS range: ' + startText + ' .. ' + endText);
  return html.slice(s, e);
}

const mockEls = {};
function makeClassList(initial = []) {
  return {
    classes: new Set(initial),
    add(...cs) { cs.forEach(c => this.classes.add(c)); },
    remove(...cs) { cs.forEach(c => this.classes.delete(c)); },
    contains(c) { return this.classes.has(c); }
  };
}
function makeEl(id, val = '') {
  return {
    id,
    value: val,
    innerHTML: '',
    textContent: '',
    disabled: false,
    dataset: {},
    style: {},
    hidden: false,
    children: [],
    _rect: { left: 120, right: 320, top: 220, bottom: 254, width: 200, height: 34 },
    _listeners: {},
    appendChild(child) { this.children.push(child); },
    addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
    dispatchEvent(ev) { (this._listeners[ev.type] || []).forEach(fn => fn(ev)); },
    contains(target) { return target === this || this.children.includes(target); },
    getBoundingClientRect() {
      if (this.id === 'loading_time_picker_popup') {
        return { width: 276, height: 136, left: parseFloat(this.style.left || 0), top: parseFloat(this.style.top || 0) };
      }
      return this._rect;
    },
    classList: makeClassList(id === 'loading_time_picker_popup' || id === 'edit_loading_time_error' ? ['hidden'] : [])
  };
}

const mockWindow = {
  innerWidth: 1280,
  innerHeight: 800,
  addEventListener() {}
};

const sandbox = {
  console,
  RegExp, Array, String, Math, Date, Object, Number, Boolean, Set, JSON,
  Event: function(type) { this.type = type; },
  window: mockWindow,
  activeItem: { data: {} },
  syncEditFormToActiveItem: () => {
    const el = mockEls['edit_loading_time'];
    if (el) sandbox.activeItem.data['LoadingTime'] = sandbox.formatTime24hWeb(el.value) || el.value;
  },
  getBranchNameForCounterWeb: () => 'DELHI',
  document: {
    documentElement: { clientWidth: 1280, clientHeight: 800 },
    addEventListener() {},
    createElement(tag) {
      return { tagName: tag.toUpperCase(), value: '', textContent: '' };
    },
    getElementById: (id) => mockEls[id] || null
  }
};
vm.createContext(sandbox);
vm.runInContext(sliceBetween('const BNF_49_COLUMNS =', '// --- Application State ---'), sandbox);
vm.runInContext(sliceBetween('var loadingTimePickerBoundWeb = false;', 'function initHybridDatePickersWeb()'), sandbox);
vm.runInContext(sliceBetween('const STEP2_INPUT_CONFIG =', 'function handleInvalidVerifyAndSave('), sandbox);
vm.runInContext(sliceBetween('function getLrMandatoryStatus(item)', 'function updateExportButtonsVerificationState()'), sandbox);

// 0. Strict 24h HH:MM validation + normalization (rejects AM/PM and out-of-range values)
for (const [rawIn, expNorm] of [
  ['00:00', '00:00'],
  ['08:30', '08:30'],
  ['12:00', '12:00'],
  ['14:30', '14:30'],
  ['17:45', '17:45'],
  ['23:59', '23:59'],
  ['8:30', '08:30'],
]) {
  if (!sandbox.parseStrictTime24hWeb(rawIn) || sandbox.formatTime24hWeb(rawIn) !== expNorm) {
    throw new Error('Expected valid normalization for ' + rawIn + ', got ' + sandbox.formatTime24hWeb(rawIn));
  }
}
for (const badIn of ['24:00', '25:70', '12:60', '03:30 PM', '11:45 AM', '08:30 am', '8:5', '03:', ':30', '']) {
  if (sandbox.parseStrictTime24hWeb(badIn)) {
    throw new Error('Expected invalid strict 24h rejection for ' + badIn);
  }
}
if (sandbox.getBnfFieldValue({ LoadingTime: '14:30' }, 'LoadingTime') !== '14:30') {
  throw new Error('Excel Preview getBnfFieldValue must preserve 14:30');
}
if (sandbox.getBnfFieldValue({ LoadingTime: '03:30 PM' }, 'LoadingTime') !== '') {
  throw new Error('Excel Preview getBnfFieldValue must reject AM/PM values');
}

// 1. Explicit invalid LoadingStartDate must return '' rather than silently falling back to GrDate
if (sandbox.resolveLoadingStartDateWeb({ LoadingStartDate: '31-02-2026', GrDate: '12-10-2026' }) !== '') {
  throw new Error('Explicit invalid LoadingStartDate must not fall back to GrDate');
}

// 2. Mandatory status: empty OrderNo/OrderDate verified=true; missing ShipmentNo or invalid LoadingDate/Time verified=false
const completeData = {
  'grno (*)': 'LR-901',
  'grdt *': '12-10-2026',
  'Customer Name *': 'HIMALAYA WELLNESS COMPANY',
  'cngr *': 'HIMALAYA WELLNESS COMPANY',
  'cngrgstno *': '27ABCDE1234F1Z5',
  'cnge *': 'APEX PHARMA',
  'goods': 'Ayurvedic Medicine',
  'Vehicle No *': 'KA23B5235',
  'Vehicle Type *': 'Market',
  'ShipmentNo': 'SHP-901',
  'Driver Name *': 'RAMESH',
  'Mobile no   *': '9876543210',
  'Liscense No *': 'KA23 20180001234',
  'Valid Up to *': '31-12-2030',
  'LoadingStartDate': '12-10-2026',
  'LoadingTime': '14:30',
  'OrderNo': '',
  'OrderDate': '',
  'freight  *': '1850',
};
const stValidNoOrder = sandbox.getLrMandatoryStatus({ data: completeData });
if (!stValidNoOrder.isVerified) {
  throw new Error('Expected verified with empty OrderNo/OrderDate, missing=' + stValidNoOrder.missingFields);
}
const stInvalidLoadingDt = sandbox.getLrMandatoryStatus({
  data: Object.assign({}, completeData, { LoadingStartDate: '31-02-2026', _loading_date_manual: 'true' })
});
if (stInvalidLoadingDt.isVerified || !stInvalidLoadingDt.missingFields.includes('LoadingStartDate')) {
  throw new Error('Expected unverified when LoadingStartDate invalid');
}
const stInvalidLoadingTm = sandbox.getLrMandatoryStatus({
  data: Object.assign({}, completeData, { LoadingTime: '25:70' })
});
if (stInvalidLoadingTm.isVerified || !stInvalidLoadingTm.missingFields.includes('LoadingTime')) {
  throw new Error('Expected unverified when LoadingTime invalid');
}
const stAmPmRejectedTm = sandbox.getLrMandatoryStatus({
  data: Object.assign({}, completeData, { LoadingTime: '03:30 PM', _loading_time_manual: 'true' })
});
if (stAmPmRejectedTm.isVerified || !stAmPmRejectedTm.missingFields.includes('LoadingTime')) {
  throw new Error('Expected unverified when manual LoadingTime contains AM/PM');
}

// 3. Simulated Step 2 + Customization inputs & Compact Time Picker DOM runtime
const baseVals = {
  edit_grno: 'LR-901', edit_grdt: '12-10-2026', edit_ewaybilldt: '12-10-2026',
  edit_customer: 'HIMALAYA WELLNESS COMPANY', edit_org: 'Delhi', edit_dest: 'Mumbai',
  edit_pickup_point: 'Delhi', edit_delivery_point: 'Mumbai',
  edit_vehno: 'KA23B5235', edit_vehtype: 'Market',
  edit_cngr: 'HIMALAYA', edit_cngrgst: '27ABCDE1234F1Z5', edit_cnge: 'APEX',
  edit_cngegst: '', edit_reference: 'REF-1', edit_shipment_no: '',
  edit_goods: 'Ayurvedic Medicine', edit_loading_date: '31-02-2026', edit_loading_time: '24:30',
  edit_loading_time_error: '',
  edit_loading_time_wrap: '',
  edit_loading_time_picker_btn: '',
  loading_time_picker_popup: '',
  ltp_hour: '', ltp_minute: '', ltp_preview: '--:--', ltp_cancel_btn: '', ltp_save_btn: '',
  edit_order_no: '', edit_order_date: '',
  custom_customer: 'HIMALAYA WELLNESS COMPANY', custom_dept: '', custom_counter: 'DELHI',
  custom_veh_category: 'Market', custom_freight: '1850', custom_product_type: 'Surface-FTL',
  custom_driver_name: 'RAMESH', custom_driver_mobile: '9876543210',
  custom_license_no: 'KA23 20180001234', custom_license_valid: '31-12-2030',
};
for (const [k, v] of Object.entries(baseVals)) mockEls[k] = makeEl(k, v);
mockEls['screen4b_customization'] = makeEl('screen4b_customization', '');

const missing = sandbox.getEmptyMandatoryFields();
sandbox.highlightEmptyFieldsStep2();

const ids = missing.map(m => m.id);
if (!ids.includes('edit_shipment_no') || !ids.includes('edit_loading_date') || !ids.includes('edit_loading_time')) {
  throw new Error('Expected missing/invalid ShipmentNo, LoadingDate, LoadingTime; got ' + JSON.stringify(ids));
}
const shipCfg = missing.find(m => m.id === 'edit_shipment_no');
if (shipCfg.tab !== 'parties' || shipCfg.tabLabel !== 'Consignor / Consignee') {
  throw new Error('ShipmentNo must point to parties tab, got ' + JSON.stringify(shipCfg));
}
if (ids.includes('edit_order_no') || ids.includes('edit_order_date')) {
  throw new Error('Optional OrderNo/OrderDate must NOT appear in missing mandatory fields: ' + JSON.stringify(ids));
}
if (!mockEls['edit_loading_date'].classList.contains('border-red-500')) {
  throw new Error('Loading Date must have red highlight when invalid');
}
if (!mockEls['edit_loading_time'].classList.contains('border-red-500') || mockEls['edit_loading_time_error'].classList.contains('hidden')) {
  throw new Error('Loading Time must have red highlight and error text when invalid (24:30)');
}
if (mockEls['edit_order_no'].classList.contains('border-red-500') || mockEls['edit_order_date'].classList.contains('border-red-500')) {
  throw new Error('Empty Order No / Order Date must NOT show red validation borders');
}

// Incomplete / AM-PM / out-of-range entries must fail UI validation
for (const badUi of ['03:30 PM', '24:00', '12:60', '08:', '25:70']) {
  mockEls['edit_loading_time'].value = badUi;
  sandbox.highlightEmptyFieldsStep2();
  if (!sandbox.getEmptyMandatoryFields().map(m => m.id).includes('edit_loading_time')) {
    throw new Error('UI must reject invalid/incomplete/AM-PM Loading Time: ' + badUi);
  }
}

// Compact Time Picker workflow (Hour 00..23, Minute 00..59, Preview HH:MM, Cancel/Save):
sandbox.openLoadingTimePickerPopupWeb();
if (mockEls['loading_time_picker_popup'].classList.contains('hidden')) {
  throw new Error('Expected popup to open on clock click');
}
if (mockEls['ltp_hour'].children.length !== 24 || mockEls['ltp_minute'].children.length !== 60) {
  throw new Error('Expected 24 hour options (00..23) and 60 minute options (00..59)');
}
if (mockEls['ltp_hour'].children[0].value !== '00' || mockEls['ltp_hour'].children[23].value !== '23') {
  throw new Error('Hour options must span 00..23');
}
if (mockEls['ltp_hour'].value !== '' || mockEls['ltp_minute'].value !== '' || mockEls['ltp_preview'].textContent !== '--:--' || !mockEls['ltp_save_btn'].disabled) {
  throw new Error('Expected selectors unselected, preview --:--, and Save disabled initially for invalid input');
}
mockEls['ltp_hour'].value = '14';
mockEls['ltp_hour'].dispatchEvent({ type: 'change' });
if (!mockEls['ltp_save_btn'].disabled || mockEls['ltp_preview'].textContent !== '14:--') {
  throw new Error('Save must stay disabled and preview show 14:-- when only Hour is selected');
}
// Cancel preserves previous text unchanged!
mockEls['edit_loading_time'].value = '25:70';
sandbox.closeLoadingTimePickerPopupWeb();
if (mockEls['edit_loading_time'].value !== '25:70' || !mockEls['loading_time_picker_popup'].classList.contains('hidden')) {
  throw new Error('Cancel must close popup without changing previous input value');
}

// Open again, select 14:30, preview updates to 14:30, Save enables & populates input + clears error
sandbox.openLoadingTimePickerPopupWeb();
mockEls['ltp_hour'].value = '14';
mockEls['ltp_hour'].dispatchEvent({ type: 'change' });
mockEls['ltp_minute'].value = '30';
mockEls['ltp_minute'].dispatchEvent({ type: 'change' });
if (mockEls['ltp_save_btn'].disabled || mockEls['ltp_preview'].textContent !== '14:30') {
  throw new Error('Save must enable and preview show 14:30 once Hour and Minute are selected');
}
sandbox.confirmLoadingTimePickerPopupWeb();
if (mockEls['edit_loading_time'].value !== '14:30' || !mockEls['loading_time_picker_popup'].classList.contains('hidden')) {
  throw new Error('Save must populate 14:30 and close popup; got ' + mockEls['edit_loading_time'].value);
}
if (mockEls['edit_loading_time'].classList.contains('border-red-500') || !mockEls['edit_loading_time_error'].classList.contains('hidden')) {
  throw new Error('Valid picked time 14:30 must clear red highlight and error text');
}

// Re-open with 14:30 already present -> dropdowns initialize to 14, 30, preview 14:30, Save enabled;
// changing selection then Cancel preserves 14:30
sandbox.openLoadingTimePickerPopupWeb();
if (mockEls['ltp_hour'].value !== '14' || mockEls['ltp_minute'].value !== '30' || mockEls['ltp_preview'].textContent !== '14:30' || mockEls['ltp_save_btn'].disabled) {
  throw new Error('Reopening popup must initialize dropdowns and preview from existing 14:30');
}
mockEls['ltp_hour'].value = '08';
mockEls['ltp_minute'].value = '05';
mockEls['ltp_hour'].dispatchEvent({ type: 'change' });
mockEls['ltp_minute'].dispatchEvent({ type: 'change' });
if (mockEls['ltp_preview'].textContent !== '08:05') {
  throw new Error('Preview must update dynamically while picking');
}
sandbox.closeLoadingTimePickerPopupWeb();
if (mockEls['edit_loading_time'].value !== '14:30') {
  throw new Error('Cancel after changing dropdowns must preserve 14:30');
}

// Midnight 00:00 selection works cleanly
sandbox.openLoadingTimePickerPopupWeb();
mockEls['ltp_hour'].value = '00';
mockEls['ltp_hour'].dispatchEvent({ type: 'change' });
mockEls['ltp_minute'].value = '00';
mockEls['ltp_minute'].dispatchEvent({ type: 'change' });
if (mockEls['ltp_save_btn'].disabled || mockEls['ltp_preview'].textContent !== '00:00') {
  throw new Error('00:00 must be selectable and enable Save');
}
sandbox.confirmLoadingTimePickerPopupWeb();
if (mockEls['edit_loading_time'].value !== '00:00') {
  throw new Error('Expected 00:00 after Save, got ' + mockEls['edit_loading_time'].value);
}

// Anchored positioning checks: flip upward when insufficient space below + clamp on narrow screen
mockWindow.innerHeight = 600;
mockWindow.innerWidth = 360;
mockEls['edit_loading_time_wrap']._rect = { left: 190, right: 344, top: 520, bottom: 554, width: 154, height: 34 };
sandbox.openLoadingTimePickerPopupWeb();
const topFlipped = parseFloat(mockEls['loading_time_picker_popup'].style.top);
const leftClamped = parseFloat(mockEls['loading_time_picker_popup'].style.left);
if (!(topFlipped < 520 && topFlipped >= 8)) {
  throw new Error('Popup must flip above anchor when space below is insufficient; top=' + topFlipped);
}
if (!(leftClamped >= 8 && leftClamped + 276 <= 352)) {
  throw new Error('Popup must clamp horizontally within narrow 360px viewport; left=' + leftClamped);
}
sandbox.closeLoadingTimePickerPopupWeb();

// Clearing Loading Date empty also fails & highlights red; valid inputs pass completely
mockEls['edit_shipment_no'].value = 'SHP-901';
mockEls['edit_loading_date'].value = '';
sandbox.highlightEmptyFieldsStep2();
const missingEmptyLd = sandbox.getEmptyMandatoryFields().map(m => m.id);
if (!missingEmptyLd.includes('edit_loading_date') || !mockEls['edit_loading_date'].classList.contains('border-red-500')) {
  throw new Error('Empty Loading Date must fail validation and highlight red');
}
mockEls['edit_loading_date'].value = '13-10-2026';
sandbox.highlightEmptyFieldsStep2();
const missingNone = sandbox.getEmptyMandatoryFields();
if (missingNone.length !== 0) {
  throw new Error('Expected 0 missing fields with empty optional Order No/Date, got ' + JSON.stringify(missingNone.map(m => m.id)));
}
console.log('WEB_RUNTIME_OK');
"""
        proc = subprocess.run(
            ["node", "-e", js_driver, str(INDEX_HTML_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node runtime verification failed:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("WEB_RUNTIME_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
