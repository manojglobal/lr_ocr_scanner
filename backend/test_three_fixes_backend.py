import unittest
import os
import sys

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, CURRENT_DIR)

from fastapi import HTTPException
from main import canonicalize_extracted_data, map_to_gr_row, GR_BNF_49_HEADERS

class TestThreeFixesBackend(unittest.TestCase):
    def test_freight_empty_by_default(self):
        # 1. Zero or empty freight must be kept strictly empty
        data1 = {"freight": "0", "freight  *": "0.00"}
        canon1 = canonicalize_extracted_data(data1)
        self.assertEqual(canon1.get("freight"), "")
        self.assertEqual(canon1.get("freight  *"), "")

        data2 = {}
        canon2 = canonicalize_extracted_data(data2)
        self.assertEqual(canon2.get("freight"), "")
        self.assertEqual(canon2.get("freight  *"), "")

    def test_freight_manual_entry_preserved(self):
        # 2. Manual freight entry must be preserved
        data = {"freight  *": "2500.50"}
        canon = canonicalize_extracted_data(data)
        self.assertEqual(canon.get("freight"), "2500.50")
        self.assertEqual(canon.get("freight  *"), "2500.50")

    def test_product_code_not_using_product_type(self):
        # 3. Product code must NOT take Product Type value
        data_missing_code = {
            "cngr *": "HIMALAYA WELLNESS COMPANY",
            "goods": "Medicines",
        }
        canon = canonicalize_extracted_data(data_missing_code)
        self.assertEqual(canon.get("productcode", ""), "")

        row = map_to_gr_row(canon, GR_BNF_49_HEADERS)
        prod_idx = GR_BNF_49_HEADERS.index("ProductName")
        self.assertEqual(row[prod_idx], "Surface-FTL")

        # But productcode in the mapped dict is NOT Surface-FTL
        self.assertEqual(canon.get("productcode", ""), "")

    def test_explicit_product_code_preserved(self):
        # 4. Explicit product code in LR is preserved
        data_with_code = {
            "cngr *": "GOLD PLUS FLOAT GLASS",
            "productcode": "HSN-7005",
            "product_type": "Global-TT",
        }
        canon = canonicalize_extracted_data(data_with_code)
        self.assertEqual(canon.get("productcode"), "HSN-7005")

        row = map_to_gr_row(canon, GR_BNF_49_HEADERS)
        prod_idx = GR_BNF_49_HEADERS.index("ProductName")
        self.assertEqual(row[prod_idx], "Global-TT")

    def test_product_code_sanitized_if_polluted(self):
        # 5. If productcode was mistakenly passed as Surface-FTL, it is sanitized
        data_polluted = {
            "cngr *": "UNICHARM INDIA PVT. LTD.",
            "productcode": "Surface-FTL",
        }
        canon = canonicalize_extracted_data(data_polluted)
        self.assertEqual(canon.get("productcode"), "")

if __name__ == "__main__":
    unittest.main()
