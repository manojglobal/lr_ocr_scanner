import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi import HTTPException

from auth_test_helpers import test_session
import main


EXPECTED_GLOBAL_DEPARTMENTS = [
    "GLOBAL-BANGLORE",
    "GLOBAL MARKETING REYN-DELHI",
    "GLOBAL REYN-MH",
    "GLOBAL-PUNJAB",
    "GLOBAL-CHENNAI",
    "GLOBAL-DEL",
    "GLOBAL-MH",
]

EXPECTED_PATANJALI_DEPARTMENTS = [
    "PATANJALI-HYDERABAD",
    "PATAN-KARANPURA",
    "PATAN-INDORE",
    "PATAN-JALNA",
    "PATAN-BHOPAL",
    "PATANJALI-INDORE",
    "PATANJALI-BHOPAL",
    "PATANJALI-JALNA",
    "PATANJALI-DEL",
]


class TestCustomerDepartmentFiltering(unittest.TestCase):
    def setUp(self):
        # Reset manifest cache so every test reads fresh from docs/ManiFest.xlsx
        main._CACHED_MANIFEST_DATA = None
        main._CACHED_MANIFEST_PARTIES = None

    def test_manifest_consolidates_global_and_patanjali_into_canonical_customers(self):
        mapping = main._load_manifest_data()
        customers = list(mapping.keys())

        # Exactly 10 consolidated customers (4 Global -> 1, 4 Patanjali -> 1, + 8 individual)
        self.assertEqual(len(customers), 10)
        self.assertIn("GLOBAL MARKETING", mapping)
        self.assertIn("PATANJALI PARIVAHAN PRIVATE LIMITED", mapping)

        # No separate Global or Patanjali entries allowed in customer selection
        for forbidden in (
            "GLOBAL MARKETING REYN",
            "GLOBAL MARKETING ( DELHI )",
            "GLOBAL MARKETING (PUNJAB)",
            "PATANJALI PARIVAHAN PVT. LTD.-INDORE",
            "PATANJALI PARIVAHAN \u2013 BHOPAL",
            "PATANJALI PARIVAHAN \u2013 JALNA",
            " PATANJALI PARIVAHAN \u2013 JALNA",
        ):
            self.assertNotIn(forbidden, mapping)

        # Combined exact departments for Global & Patanjali
        self.assertEqual(set(mapping["GLOBAL MARKETING"]), set(EXPECTED_GLOBAL_DEPARTMENTS))
        self.assertEqual(len(mapping["GLOBAL MARKETING"]), len(EXPECTED_GLOBAL_DEPARTMENTS))
        self.assertEqual(set(mapping["PATANJALI PARIVAHAN PRIVATE LIMITED"]), set(EXPECTED_PATANJALI_DEPARTMENTS))
        self.assertEqual(len(mapping["PATANJALI PARIVAHAN PRIVATE LIMITED"]), len(EXPECTED_PATANJALI_DEPARTMENTS))

        # Other customers retain individual exact mappings (including trailing spaces & punctuation)
        self.assertIn("HIMALAYA-ZIRAKPUR ", mapping["HIMALAYA WELLNESS COMPANY"])
        self.assertIn("HIMALAYA - VIJAYAWADA", mapping["HIMALAYA WELLNESS COMPANY"])
        self.assertIn("HIM - TUMKUR", mapping["HIMALAYA WELLNESS COMPANY"])
        self.assertEqual(mapping["INDRA HOSIERY MILLS"], ["INDIRA-LUDHIANA"])
        self.assertEqual(mapping["VESCO CYCLE"], ["VESCO-LUDHIANA"])
        self.assertEqual(mapping["HI TECH INTERNATIONAL"], ["HI TECH-LUDH"])
        self.assertEqual(mapping["MONTE CARLO FASHIONS LIMITED"], ["MONTE CARLO-LUDH"])
        self.assertEqual(mapping["UM ORTHOTICS PRIVATE LIMITED"], ["UM ORTHOTICS-LUDH"])
        self.assertEqual(mapping["GOLD PLUS FLOAT GLASS PRIVATE LIMITED"], ["GOLD PLUS-BELGUAM"])
        self.assertEqual(mapping["SHREE CIMENT"], ["SHREE CIMENT- MH"])

    def test_api_master_manifest_returns_consolidated_customers(self):
        with test_session(mobile="9876501122") as auth_header:
            res = asyncio.run(main.api_get_master_manifest(authorization=auth_header))
        self.assertTrue(res["success"])
        self.assertEqual(len(res["customers"]), 10)
        self.assertIn("GLOBAL MARKETING", res["customers"])
        self.assertIn("PATANJALI PARIVAHAN PRIVATE LIMITED", res["customers"])
        self.assertNotIn("GLOBAL MARKETING REYN", res["customers"])
        self.assertNotIn("PATANJALI PARIVAHAN PVT. LTD.-INDORE", res["customers"])

    def test_get_departments_for_customer_filters_strictly(self):
        # Global variants all map to GLOBAL MARKETING -> only 7 Global departments
        for global_alias in (
            "GLOBAL MARKETING",
            "Global Marketing",
            "GLOBAL MARKETING REYN",
            "GLOBAL MARKETING ( DELHI )",
            "GLOBAL MARKETING (PUNJAB)",
            "GLOBAL",
        ):
            depts = main.get_departments_for_customer(global_alias)
            self.assertEqual(set(depts), set(EXPECTED_GLOBAL_DEPARTMENTS))
            self.assertNotIn("HIMALAYA-DELHI", depts)
            self.assertNotIn("PATANJALI-HYDERABAD", depts)

        # Patanjali variants all map to PATANJALI PARIVAHAN PRIVATE LIMITED -> only 9 Patanjali departments
        for pat_alias in (
            "PATANJALI PARIVAHAN PRIVATE LIMITED",
            "Patanjali Parivahan Private Limited",
            "PATANJALI PARIVAHAN PVT. LTD.-INDORE",
            "PATANJALI PARIVAHAN \u2013 BHOPAL",
            " PATANJALI PARIVAHAN \u2013 JALNA",
        ):
            depts = main.get_departments_for_customer(pat_alias)
            self.assertEqual(set(depts), set(EXPECTED_PATANJALI_DEPARTMENTS))
            self.assertNotIn("GLOBAL-BANGLORE", depts)
            self.assertNotIn("HIMALAYA-DELHI", depts)

        # Individual customers show only their own departments
        self.assertEqual(main.get_departments_for_customer("SHREE CIMENT"), ["SHREE CIMENT- MH"])
        self.assertEqual(main.get_departments_for_customer("GOLD PLUS FLOAT GLASS PRIVATE LIMITED"), ["GOLD PLUS-BELGUAM"])

        # Empty or unmapped customer -> empty list (no cross-customer leakage)
        self.assertEqual(main.get_departments_for_customer(""), [])
        self.assertEqual(main.get_departments_for_customer("UNMAPPED LOGISTICS LTD"), [])

    def test_validate_department_exact_enforces_customer_mapping(self):
        # Valid within customer group
        self.assertTrue(main.validate_department_exact("GLOBAL-BANGLORE", "GLOBAL MARKETING"))
        self.assertTrue(main.validate_department_exact("GLOBAL MARKETING REYN-DELHI", "Global Marketing"))
        self.assertTrue(main.validate_department_exact("GLOBAL REYN-MH", "GLOBAL MARKETING"))
        self.assertTrue(main.validate_department_exact("PATANJALI-INDORE", "PATANJALI PARIVAHAN PRIVATE LIMITED"))
        self.assertTrue(main.validate_department_exact("PATAN-BHOPAL", "Patanjali Parivahan Private Limited"))
        self.assertTrue(main.validate_department_exact("HIMALAYA-ZIRAKPUR ", "HIMALAYA WELLNESS COMPANY"))
        self.assertTrue(main.validate_department_exact("", "GLOBAL MARKETING"))

        # Cross-customer mismatch MUST be rejected
        self.assertFalse(main.validate_department_exact("HIMALAYA-DELHI", "GLOBAL MARKETING"))
        self.assertFalse(main.validate_department_exact("PATANJALI-HYDERABAD", "GLOBAL MARKETING"))
        self.assertFalse(main.validate_department_exact("GLOBAL-BANGLORE", "PATANJALI PARIVAHAN PRIVATE LIMITED"))
        self.assertFalse(main.validate_department_exact("HIMALAYA-DELHI", "PATANJALI PARIVAHAN PRIVATE LIMITED"))
        self.assertFalse(main.validate_department_exact("GLOBAL-DEL", "HIMALAYA WELLNESS COMPANY"))
        # Missing trailing space still rejected
        self.assertFalse(main.validate_department_exact("HIMALAYA-ZIRAKPUR", "HIMALAYA WELLNESS COMPANY"))

    def test_validate_export_docs_rejects_cross_customer_department(self):
        bad_doc = main.SingleDocumentExport(
            filename="cross_cust.pdf",
            data={
                "grno (*)": "51001",
                "grdt *": "26-12-2026",
                "Customer Name *": "Global Marketing",
                "Depatment Name": "HIMALAYA-DELHI",
                "Counter": "DELHI",
                "cngrgstno *": "07AJYPK4522G1ZX",
                "freight  *": "5000",
            },
        )
        with self.assertRaises(HTTPException) as ctx:
            main._validate_export_docs([bad_doc])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("GLOBAL MARKETING", ctx.exception.detail)

        good_doc = main.SingleDocumentExport(
            filename="valid_global.pdf",
            data={
                "grno (*)": "51002",
                "grdt *": "26-12-2026",
                "Customer Name *": "Global Marketing",
                "Depatment Name": "GLOBAL MARKETING REYN-DELHI",
                "Counter": "DELHI",
                "cngrgstno *": "07AJYPK4522G1ZX",
                "freight  *": "5000",
            },
        )
        main._validate_export_docs([good_doc])

    def test_web_js_customer_grouping_filtering_and_stale_clear(self):
        html_path = os.path.join(CURRENT_DIR, "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()

        # Verify required Web helper functions exist
        for marker in (
            "GLOBAL_CANONICAL_CUSTOMER_WEB",
            "PATANJALI_CANONICAL_CUSTOMER_WEB",
            "function normalizeManifestCustomerNameWeb(",
            "function normalizeManifestMappingWeb(",
            "function resolveManifestCustomerKeyWeb(",
            "function isDepartmentValidForCustomerWeb(",
        ):
            self.assertIn(marker, html)

        node_exe = shutil.which("node")
        if not node_exe:
            return

        # Extract the Web helper block from GLOBAL_CANONICAL_CUSTOMER_WEB through onCustomerSelectedWeb
        start_idx = html.index("const GLOBAL_CANONICAL_CUSTOMER_WEB =")
        end_idx = html.index("function populateCustomizationForm(item)")
        js_slice = html[start_idx:end_idx]

        raw_manifest = json.dumps(main._load_manifest_data())
        raw_unmerged = json.dumps({
            "GLOBAL MARKETING": ["GLOBAL-BANGLORE", "GLOBAL-PUNJAB", "GLOBAL-CHENNAI", "GLOBAL-MH", "GLOBAL-DEL"],
            "GLOBAL MARKETING REYN": ["GLOBAL MARKETING REYN-DELHI", "GLOBAL REYN-MH"],
            "GLOBAL MARKETING ( DELHI )": ["GLOBAL-DEL"],
            "GLOBAL MARKETING (PUNJAB)": ["GLOBAL-PUNJAB"],
            "PATANJALI PARIVAHAN PRIVATE LIMITED": ["PATANJALI-HYDERABAD", "PATAN-KARANPURA", "PATAN-INDORE", "PATAN-JALNA", "PATAN-BHOPAL", "PATANJALI-DEL"],
            "PATANJALI PARIVAHAN PVT. LTD.-INDORE": ["PATANJALI-INDORE"],
            "PATANJALI PARIVAHAN \u2013 BHOPAL": ["PATANJALI-BHOPAL"],
            " PATANJALI PARIVAHAN \u2013 JALNA": ["PATANJALI-JALNA"],
            "HIMALAYA WELLNESS COMPANY": ["HIMALAYA-DELHI", "HIMALAYA-ZIRAKPUR ", "HIM - TUMKUR"],
            "SHREE CIMENT": ["SHREE CIMENT- MH"],
        })

        runner = f"""
const assert = require('assert');
let masterCustomersMapping = {{}};
let masterDepartmentOptionsWeb = [];
let activeItem = {{ data: {{ 'Depatment Name': 'HIMALAYA-DELHI', 'department': 'HIMALAYA-DELHI' }} }};
const dom = {{
  custom_customer: {{ value: 'HIMALAYA WELLNESS COMPANY' }},
  edit_customer: {{ value: 'HIMALAYA WELLNESS COMPANY' }},
  custom_dept: {{ value: 'HIMALAYA-DELHI' }},
  dept_dropdown: {{ classList: {{ contains: () => true }} }},
  edit_cngrgst: {{ value: '' }},
}};
const document = {{ getElementById: (id) => dom[id] || null }};
function matchPartyGstWeb() {{ return ''; }}
function renderDepartmentDropdownWeb() {{}}

{js_slice}

// 1. Raw unmerged manifest normalizes into grouped Global & Patanjali
masterCustomersMapping = normalizeManifestMappingWeb({raw_unmerged});
const custKeys = Object.keys(masterCustomersMapping);
assert.strictEqual(custKeys.includes('GLOBAL MARKETING'), true);
assert.strictEqual(custKeys.includes('PATANJALI PARIVAHAN PRIVATE LIMITED'), true);
assert.strictEqual(custKeys.includes('GLOBAL MARKETING REYN'), false);
assert.strictEqual(custKeys.includes('GLOBAL MARKETING ( DELHI )'), false);
assert.strictEqual(custKeys.includes('PATANJALI PARIVAHAN PVT. LTD.-INDORE'), false);

// 2. Selecting Global shows ONLY 7 Global departments
const globalOpts = getDepartmentDropdownOptionsWeb('Global Marketing');
assert.strictEqual(globalOpts.length, 7);
assert.strictEqual(globalOpts.includes('GLOBAL MARKETING REYN-DELHI'), true);
assert.strictEqual(globalOpts.includes('GLOBAL-BANGLORE'), true);
assert.strictEqual(globalOpts.includes('HIMALAYA-DELHI'), false);

// 3. Selecting Patanjali shows ONLY 9 Patanjali departments
const patOpts = getDepartmentDropdownOptionsWeb('PATANJALI PARIVAHAN PRIVATE LIMITED');
assert.strictEqual(patOpts.length, 9);
assert.strictEqual(patOpts.includes('PATANJALI-INDORE'), true);
assert.strictEqual(patOpts.includes('PATAN-KARANPURA'), true);
assert.strictEqual(patOpts.includes('GLOBAL-BANGLORE'), false);

// 4. Exact spaces preserved & individual customer mapping retained
assert.deepStrictEqual(getDepartmentDropdownOptionsWeb('SHREE CIMENT'), ['SHREE CIMENT- MH']);
assert.strictEqual(isDepartmentValidForCustomerWeb('HIMALAYA-ZIRAKPUR ', 'HIMALAYA WELLNESS COMPANY'), true);
assert.strictEqual(isDepartmentValidForCustomerWeb('HIMALAYA-DELHI', 'GLOBAL MARKETING'), false);
assert.strictEqual(isDepartmentValidForCustomerWeb('GLOBAL REYN-MH', 'Global Marketing'), true);

// 5. Switching customer from Himalaya -> Global clears stale HIMALAYA-DELHI
dom.custom_customer.value = 'GLOBAL MARKETING';
dom.edit_customer.value = 'GLOBAL MARKETING';
onCustomerSelectedWeb();
assert.strictEqual(dom.custom_dept.value, '');
assert.strictEqual(activeItem.data['Depatment Name'], '');

// 6. Keeping valid department when switching within same customer group
dom.custom_dept.value = 'GLOBAL-DEL';
activeItem.data['Depatment Name'] = 'GLOBAL-DEL';
dom.custom_customer.value = 'Global Marketing';
onCustomerSelectedWeb();
assert.strictEqual(dom.custom_dept.value, 'GLOBAL-DEL');

// 7. Full backend manifest parity check
masterCustomersMapping = normalizeManifestMappingWeb({raw_manifest});
assert.strictEqual(Object.keys(masterCustomersMapping).length, 10);
console.log('WEB_DEPT_FILTER_OK');
"""
        proc = subprocess.run([node_exe, "-e", runner], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, f"Node Web JS test failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn("WEB_DEPT_FILTER_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
