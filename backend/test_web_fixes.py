import asyncio
import io
import os
import sys
import unittest
from unittest.mock import patch
import openpyxl

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, CURRENT_DIR)

import main
from auth_test_helpers import test_session


class TestWebVersionFixes(unittest.TestCase):
    def test_get_branch_name_for_counter_all_master_rows(self):
        records = main._load_booking_counter_records()
        self.assertEqual(len(records), 30, "BookingCounterMast.xlsx should have 30 counter records")

        for rec in records:
            cnt = rec["counter_name"]
            expected_br = rec["branch_name"]
            self.assertEqual(
                main.get_branch_name_for_counter(cnt),
                expected_br,
                f"Counter {cnt!r} must map to branch {expected_br!r}",
            )

        # Spot checks for key counters including numeric '1' and trimmed branches
        self.assertEqual(main.get_branch_name_for_counter("KOL"), "KOLKATA")
        self.assertEqual(main.get_branch_name_for_counter("BANG-01"), "BANGLORE")
        self.assertEqual(main.get_branch_name_for_counter("1"), "NAGPUR_1")
        self.assertEqual(main.get_branch_name_for_counter("BHIWANDI-01"), "BHIWANDI_1")
        self.assertEqual(main.get_branch_name_for_counter("PATIALA"), "PATIALA BRANCH")
        self.assertEqual(main.get_branch_name_for_counter(""), "")
        self.assertEqual(main.get_branch_name_for_counter(None), "")

    def test_web_mode_clears_three_fields_and_sets_branch_from_counter(self):
        headers = main.LR_FORMAT_49_HEADERS
        col_idx = {h: i for i, h in enumerate(headers)}

        doc = {
            "grno (*)": "32752",
            "grdt *": "12/10/2026",
            "Customer Name *": "HIMALAYA WELLNESS COMPANY",
            "Depatment Name": "HIMALAYA-KOL",
            "Counter": "KOL",
            "Counter name": "KOL",
            "branchrefcode": "KOL",  # stale counter value in branchrefcode must NOT win
            "Branch": "KOL",         # stale counter value in Branch must NOT win
            "orgrefcode": "Kolkata",
            "freight  *": "5000",
            "custrefcode": "CM001",
            "CustomerRefcode": "CM001",
            "staxpaidby": "C",
            "dlvtype": "D",
            "DeliveryType": "D",
        }

        row_web = main.map_to_gr_row(doc, headers, web_mode=True)
        self.assertEqual(row_web[col_idx["Branch"]], "KOLKATA")
        self.assertEqual(row_web[col_idx["Countername"]], "KOL")
        self.assertIsNone(row_web[col_idx["CustomerRefcode"]])
        self.assertIsNone(row_web[col_idx["staxpaidby"]])
        self.assertIsNone(row_web[col_idx["DeliveryType"]])

        # Verify numeric counter '1' -> Branch 'NAGPUR_1' while Countername remains 1
        doc_nagpur = {
            "grno (*)": "33118",
            "grdt *": "12/10/2026",
            "Customer Name *": "HIMALAYA WELLNESS COMPANY",
            "Depatment Name": "HIMALAYA-NAGPUR",
            "Counter": "1",
            "orgrefcode": "Nagpur",
            "freight  *": "4200",
        }
        row_nagpur = main.map_to_gr_row(doc_nagpur, headers, web_mode=True)
        self.assertEqual(row_nagpur[col_idx["Branch"]], "NAGPUR_1")
        self.assertEqual(row_nagpur[col_idx["Countername"]], 1)
        self.assertIsNone(row_nagpur[col_idx["CustomerRefcode"]])
        self.assertIsNone(row_nagpur[col_idx["staxpaidby"]])
        self.assertIsNone(row_nagpur[col_idx["DeliveryType"]])

    def test_non_web_mode_preserves_existing_behavior(self):
        headers = main.LR_FORMAT_49_HEADERS
        col_idx = {h: i for i, h in enumerate(headers)}

        doc = {
            "grno (*)": "32752",
            "grdt *": "12/10/2026",
            "Customer Name *": "HIMALAYA WELLNESS COMPANY",
            "Depatment Name": "HIMALAYA-KOL",
            "Counter": "KOL",
            "branchrefcode": "KOL",
            "orgrefcode": "Kolkata",
            "freight  *": "5000",
        }
        row_default = main.map_to_gr_row(doc, headers)
        self.assertEqual(row_default[col_idx["Branch"]], "KOL")
        self.assertEqual(row_default[col_idx["Countername"]], "KOL")
        self.assertEqual(row_default[col_idx["CustomerRefcode"]], "CM001")
        self.assertEqual(row_default[col_idx["staxpaidby"]], "C")
        self.assertEqual(row_default[col_idx["DeliveryType"]], "G")

    def test_build_workbook_web_mode_both_sheets(self):
        doc = main.SingleDocumentExport(
            filename="test_kol.pdf",
            document_title="Test LR",
            data={
                "grno (*)": "32752",
                "grdt *": "12/10/2026",
                "Customer Name *": "HIMALAYA WELLNESS COMPANY",
                "Depatment Name": "HIMALAYA-KOL",
                "Counter": "KOL",
                "Counter name": "KOL",
                "branchrefcode": "KOL",
                "orgrefcode": "Kolkata",
                "freight  *": "5000",
                "custrefcode": "CM001",
                "staxpaidby": "E",
                "dlvtype": "G",
            },
        )
        # User download workbook (Sheet1 row 1 headers, row 2 data)
        _, user_bytes, _, _ = main._build_workbook_for_docs(
            [doc], format_type="gr_bnf_49", include_audit_meta=False, web_mode=True
        )
        wb_user = openpyxl.load_workbook(io.BytesIO(user_bytes), data_only=True)
        ws1 = wb_user["Sheet1"]
        headers_1 = [ws1.cell(1, c).value for c in range(1, ws1.max_column + 1)]
        row_1 = {h: ws1.cell(2, i + 1).value for i, h in enumerate(headers_1)}
        self.assertEqual(row_1["Branch"], "KOLKATA")
        self.assertEqual(row_1["Countername"], "KOL")
        self.assertIsNone(row_1["CustomerRefcode"])
        self.assertIsNone(row_1["staxpaidby"])
        self.assertIsNone(row_1["DeliveryType"])
        wb_user.close()

        # Audit workbook (Sheet1 row 5 headers + row 6 data, History row 5 headers + row 6 data)
        _, audit_bytes, _, _ = main._build_workbook_for_docs(
            [doc], format_type="gr_bnf_49", include_audit_meta=True, web_mode=True
        )
        wb_audit = openpyxl.load_workbook(io.BytesIO(audit_bytes), data_only=True)
        ws_h = wb_audit["History"]
        headers_h = [ws_h.cell(5, c).value for c in range(1, ws_h.max_column + 1)]
        row_h = {h: ws_h.cell(6, i + 1).value for i, h in enumerate(headers_h)}
        self.assertEqual(row_h["Branch"], "KOLKATA")
        self.assertEqual(row_h["Countername"], "KOL")
        self.assertIsNone(row_h["CustomerRefcode"])
        self.assertIsNone(row_h["staxpaidby"])
        self.assertIsNone(row_h["DeliveryType"])
        wb_audit.close()

    def test_generate_excel_endpoint_web_vs_default(self):
        auth = self.enterContext(test_session())
        async def _consume_streaming(resp):
            chunks = []
            async for chunk in resp.body_iterator:
                chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
            return b"".join(chunks)

        req_web = main.ExcelExportRequest(
            documents=[
                main.SingleDocumentExport(
                    filename="test_blr.pdf",
                    document_title="Test LR",
                    data={
                        "grno (*)": "32999",
                        "grdt *": "15/10/2026",
                        "Customer Name *": "HIMALAYA WELLNESS COMPANY",
                        "Depatment Name": "HIMALAYA-BANGLORE",
                        "Counter": "BANG-01",
                        "branchrefcode": "BANG-01",
                        "orgrefcode": "Banglore",
                        "freight  *": "4800",
                        "custrefcode": "CM001",
                        "staxpaidby": "C",
                        "dlvtype": "D",
                    },
                )
            ],
            format_type="gr_bnf_49",
            client_source="web",
        )
        resp_web = asyncio.run(main.generate_excel(req_web, authorization=auth))
        self.assertEqual(resp_web.status_code, 200)
        raw_web = asyncio.run(_consume_streaming(resp_web))
        wb = openpyxl.load_workbook(io.BytesIO(raw_web), data_only=True)
        ws = wb["Sheet1"]
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        row = {h: ws.cell(2, i + 1).value for i, h in enumerate(headers)}
        self.assertEqual(row["Branch"], "BANGLORE")
        self.assertEqual(row["Countername"], "BANG-01")
        self.assertIsNone(row["CustomerRefcode"])
        self.assertIsNone(row["staxpaidby"])
        self.assertIsNone(row["DeliveryType"])
        wb.close()

        # Verify default (non-web) request keeps existing non-web behavior intact
        req_default = main.ExcelExportRequest(
            documents=req_web.documents,
            format_type="gr_bnf_49",
        )
        resp_default = asyncio.run(main.generate_excel(req_default, authorization=auth))
        raw_default = asyncio.run(_consume_streaming(resp_default))
        wb_def = openpyxl.load_workbook(io.BytesIO(raw_default), data_only=True)
        ws_def = wb_def["Sheet1"]
        row_def = {h: ws_def.cell(2, i + 1).value for i, h in enumerate(headers)}
        self.assertEqual(row_def["Branch"], "BANG-01")
        self.assertEqual(row_def["Countername"], "BANG-01")
        self.assertEqual(row_def["CustomerRefcode"], "CM001")
        self.assertEqual(row_def["staxpaidby"], "C")
        self.assertEqual(row_def["DeliveryType"], "D")
        wb_def.close()

    def test_export_excel_meta_and_download_all_web_mode(self):
        auth = self.enterContext(test_session())
        async def _consume_streaming(resp):
            chunks = []
            async for chunk in resp.body_iterator:
                chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
            return b"".join(chunks)

        sample_doc = main.SingleDocumentExport(
            filename="test_bhiwandi.pdf",
            document_title="Test LR",
            data={
                "grno (*)": "33510",
                "grdt *": "31/10/2026",
                "Customer Name *": "HIMALAYA WELLNESS COMPANY",
                "Depatment Name": "HIMALAYA-BHIWANDI",
                "Counter": "BHIWANDI-01",
                "Counter name": "BHIWANDI-01",
                "branchrefcode": "BHIWANDI-01",
                "orgrefcode": "Bhiwandi",
                "freight  *": "12000",
                "custrefcode": "CM001",
                "staxpaidby": "C",
                "dlvtype": "D",
            },
        )
        req_meta = main.ExportMetaRequest(
            documents=[sample_doc],
            format_type="gr_bnf_49",
            user_name="Web QA",
            user_mobile="9876543210",
            client_source="web",
        )

        with (
            patch.object(main.audit_snapshot, "save_dual_exports", return_value=("u.xlsx", "", "a.xlsx", "a_path")),
            patch.object(main.audit_snapshot, "generate_lightweight_snapshot", return_value={"export_id": "EXP_TEST"}),
            patch.object(main.audit_snapshot, "record_export_audit", return_value=None),
            patch.object(main.file_lifecycle_service, "_load_registry", return_value={}),
            patch.object(main.file_lifecycle_service, "record_file_creation", return_value={"created_at": "2026-11-19T12:00:00Z"}),
            patch.object(main.file_lifecycle_service, "record_file_export", return_value=None),
            patch.object(main.user_cloud_service, "record_generated_excel", return_value=None),
        ):
            res = asyncio.run(main.api_export_excel_meta(req_meta, authorization=auth))
            self.assertTrue(res.get("success"))
            user_bytes = main._USER_EXCEL_BYTES_CACHE.get(res["export_id"])
            self.assertIsNotNone(user_bytes)
            wb = openpyxl.load_workbook(io.BytesIO(user_bytes), data_only=True)
            ws = wb["Sheet1"]
            headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
            row = {h: ws.cell(2, i + 1).value for i, h in enumerate(headers)}
            self.assertEqual(row["Branch"], "BHIWANDI_1")
            self.assertEqual(row["Countername"], "BHIWANDI-01")
            self.assertIsNone(row["CustomerRefcode"])
            self.assertIsNone(row["staxpaidby"])
            self.assertIsNone(row["DeliveryType"])
            wb.close()
            # Clean test cache entries
            for k in list(main._USER_EXCEL_BYTES_CACHE.keys()):
                if res["export_id"] in k or main._USER_EXCEL_BYTES_CACHE[k] is user_bytes:
                    main._USER_EXCEL_BYTES_CACHE.pop(k, None)

        fake_logs = [
            {
                "documents": [
                    {
                        "filename": "test_bhiwandi.pdf",
                        "document_title": "Test LR",
                        "data": dict(sample_doc.data),
                    }
                ]
            }
        ]
        with patch.object(main.audit_snapshot, "get_user_audit_history", return_value=fake_logs):
            resp_all = asyncio.run(main.download_all_user_exports(authorization=auth, mobile="9876543210", client_source="web"))
            raw_all = asyncio.run(_consume_streaming(resp_all))
            wb_all = openpyxl.load_workbook(io.BytesIO(raw_all), data_only=True)
            ws_all = wb_all["Sheet1"]
            headers_all = [ws_all.cell(1, c).value for c in range(1, ws_all.max_column + 1)]
            row_all = {h: ws_all.cell(2, i + 1).value for i, h in enumerate(headers_all)}
            self.assertEqual(row_all["Branch"], "BHIWANDI_1")
            self.assertEqual(row_all["Countername"], "BHIWANDI-01")
            self.assertIsNone(row_all["CustomerRefcode"])
            self.assertIsNone(row_all["staxpaidby"])
            self.assertIsNone(row_all["DeliveryType"])
            wb_all.close()

    def test_unicharm_web_defaults_customer_to_global_marketing_only_on_web(self):
        headers = main.LR_FORMAT_49_HEADERS
        col_idx = {h: i for i, h in enumerate(headers)}

        unicharm_payload = {
            "grno (*)": "32550",
            "grdt *": "29/09/2026",
            "Customer Name *": "UNICHARM INDIA PVT. LTD.",
            "cngr *": "UNICHARM INDIA PVT. LTD., Village Mau, Gurugram",
            "cngrgstno *": "06AABCU0113A2ZA",
            "cnge *": "GLOBAL MARKETING, Ambala",
            "orgrefcode": "DELHI",
            "destrefcode": "AMBALA",
            "freight  *": "12500",
        }

        # 1. Web canonicalize + map_to_gr_row defaults Customer to "Global Marketing" while keeping Consignor intact
        canon_web = main.canonicalize_extracted_data(dict(unicharm_payload), web_mode=True)
        self.assertEqual(canon_web["Customer Name *"], "Global Marketing")
        self.assertEqual(canon_web["Customer"], "Global Marketing")
        self.assertEqual(canon_web["cngr *"], "UNICHARM INDIA PVT. LTD., Village Mau, Gurugram")

        row_web = main.map_to_gr_row(dict(unicharm_payload), headers, web_mode=True)
        self.assertEqual(row_web[col_idx["Customer"]], "Global Marketing")
        self.assertEqual(row_web[col_idx["Consignor"]], "UNICHARM INDIA PVT. LTD., Village Mau, Gurugram")

        # 2. Non-web (Android / default) canonicalize + map_to_gr_row preserves "UNICHARM INDIA PVT. LTD."
        canon_default = main.canonicalize_extracted_data(dict(unicharm_payload), web_mode=False)
        self.assertEqual(canon_default["Customer Name *"], "UNICHARM INDIA PVT. LTD.")
        row_default = main.map_to_gr_row(dict(unicharm_payload), headers, web_mode=False)
        self.assertEqual(row_default[col_idx["Customer"]], "UNICHARM INDIA PVT. LTD.")

        # 3. Explicit manual override on Web (e.g. GLOBAL MARKETING REYN) is preserved
        manual_override = dict(unicharm_payload)
        manual_override["Customer Name *"] = "GLOBAL MARKETING REYN"
        manual_override["Customer"] = "GLOBAL MARKETING REYN"
        row_override = main.map_to_gr_row(manual_override, headers, web_mode=True)
        self.assertEqual(row_override[col_idx["Customer"]], "GLOBAL MARKETING REYN")

        # 4. Other customers remain completely untouched on Web
        himalaya_doc = {
            "grno (*)": "32752",
            "grdt *": "12/10/2026",
            "Customer Name *": "HIMALAYA WELLNESS COMPANY",
            "Depatment Name": "HIMALAYA-KOL",
            "Counter": "KOL",
            "cngr *": "Himalaya Wellness Company, Makali Bangalore",
            "freight  *": "5000",
        }
        row_him = main.map_to_gr_row(himalaya_doc, headers, web_mode=True)
        self.assertEqual(row_him[col_idx["Customer"]], "HIMALAYA WELLNESS COMPANY")

    def test_extract_handwriting_unicharm_web_vs_default(self):
        auth = self.enterContext(test_session())
        from starlette.datastructures import FormData, Headers, UploadFile
        from PIL import Image, ImageDraw

        fake_gemini_json = """{
            "is_valid_lr": true,
            "has_consignment_note": true,
            "document_type": "consignment_note",
            "has_parties_or_movement": true,
            "has_cargo_or_vehicle": true,
            "has_freight_terms": true,
            "has_multiple_different_lrs": false,
            "detected_lr_numbers": ["33306"],
            "page_lr_entries": [{"page_label": "Page 1", "is_consignment_note": true, "lr_number": "33306", "doc_type": "consignment_note"}],
            "document_title": "Unicharm LR 33306",
            "key_value_pairs": [
                {"key": "grno (*)", "value": "33306"},
                {"key": "LR No *", "value": "33306"},
                {"key": "grdt *", "value": "29/09/2026"},
                {"key": "Customer Name *", "value": "UNICHARM INDIA PVT. LTD."},
                {"key": "cngr *", "value": "UNICHARM INDIA PVT. LTD., Sanand, Gujarat"},
                {"key": "cnge *", "value": "GLOBAL MARKETING, Ambala"},
                {"key": "orgrefcode", "value": "SANAND"},
                {"key": "destrefcode", "value": "AMBALA"},
                {"key": "Vehicle No *", "value": "RJ18GB7132"},
                {"key": "bookedpckgs", "value": "797"}
            ]
        }"""

        class _FakeResp:
            text = fake_gemini_json

        class _FakeModel:
            def __init__(self, *args, **kwargs):
                pass
            def generate_content(self, *args, **kwargs):
                return _FakeResp()

        class _FakeRequest:
            def __init__(self, upload, client_source=None):
                items = [("file", upload)]
                if client_source is not None:
                    items.append(("client_source", client_source))
                self._form = FormData(items)
            async def form(self):
                return self._form

        # Build a non-blank 120x120 RGB JPEG in memory so blank-image guard passes
        img = Image.new("RGB", (120, 120), "white")
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 10, 110, 110], outline="black", width=3)
        draw.text((20, 45), "UNICHARM 33306", fill="black")
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        img_bytes = buf.getvalue()

        with (
            patch.object(main.genai, "GenerativeModel", _FakeModel),
            patch.object(main.audit_snapshot, "save_uploaded_lr_document", return_value=("test_33306.jpg", os.path.join(main.UPLOAD_LR_DIR, "test_33306.jpg"))),
            patch.object(main.file_lifecycle_service, "record_file_creation", return_value={"versions": []}),
            patch.object(main.user_cloud_service, "record_uploaded_lr", return_value=None),
        ):
            # 1. Web upload (scanned filename without 'unicharm' in name) -> must return "Global Marketing"
            uf_web = UploadFile(io.BytesIO(img_bytes), filename="33306.jpg", headers=Headers({"content-type": "image/jpeg"}))
            parsed_web = asyncio.run(
                main.extract_handwriting(
                    authorization=auth, request=_FakeRequest(uf_web, client_source="web"),
                    file=uf_web,
                    user_mobile="9876543210",
                    user_name="Web QA",
                    client_source="web",
                )
            )
            self.assertEqual(parsed_web.data["Customer Name *"], "Global Marketing")
            self.assertEqual(parsed_web.data["Customer"], "Global Marketing")
            self.assertEqual(parsed_web.data["cngr *"], "UNICHARM INDIA PVT. LTD., Sanand, Gujarat")
            kv_web = {item.key: item.value for item in parsed_web.key_value_pairs}
            self.assertEqual(kv_web["Customer Name *"], "Global Marketing")

            # 2. Non-web upload (no client_source) -> must keep "UNICHARM INDIA PVT. LTD."
            uf_android = UploadFile(io.BytesIO(img_bytes), filename="33306.jpg", headers=Headers({"content-type": "image/jpeg"}))
            parsed_android = asyncio.run(
                main.extract_handwriting(
                    authorization=auth, request=_FakeRequest(uf_android, client_source=None),
                    file=uf_android,
                    user_mobile="9876543210",
                    user_name="Android QA",
                    client_source=None,
                )
            )
            self.assertEqual(parsed_android.data["Customer Name *"], "UNICHARM INDIA PVT. LTD.")

            # 3. Also verify real sample Unicharm PDF (docs/Vuicharm/33306.pdf) when present
            sample_pdf = os.path.join(os.path.dirname(CURRENT_DIR), "docs", "Vuicharm", "33306.pdf")
            if os.path.isfile(sample_pdf):
                with open(sample_pdf, "rb") as pf:
                    pdf_bytes = pf.read()
                uf_pdf = UploadFile(io.BytesIO(pdf_bytes), filename="33306.pdf", headers=Headers({"content-type": "application/pdf"}))
                parsed_pdf = asyncio.run(
                    main.extract_handwriting(
                        authorization=auth, request=_FakeRequest(uf_pdf, client_source="web"),
                        file=uf_pdf,
                        user_mobile="9876543210",
                        user_name="Web QA",
                        client_source="web",
                    )
                )
                try:
                    self.assertEqual(parsed_pdf.data["Customer Name *"], "Global Marketing")
                    self.assertEqual(parsed_pdf.data["cngr *"], "UNICHARM INDIA PVT. LTD., Sanand, Gujarat")
                finally:
                    # Clean up preview jpg written during sample PDF test if any
                    for p_url in getattr(parsed_pdf, "preview_pages", []) or []:
                        fname = os.path.basename(p_url)
                        fp = os.path.join(main.UPLOAD_LR_DIR, fname)
                        if os.path.isfile(fp) and "33306" in fname:
                            try:
                                os.remove(fp)
                            except OSError:
                                pass

    def test_web_index_html_has_unicharm_global_marketing_rules(self):
        index_path = os.path.join(CURRENT_DIR, "static", "index.html")
        with open(index_path, encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("normalizeUnicharmCustomerWeb", html)
        self.assertIn("WEB_UNICHARM_DEFAULT_CUSTOMER = 'Global Marketing'", html)
        self.assertIn("formData.append('client_source', 'web')", html)

    def test_web_index_html_has_unified_live_searchable_dropdowns(self):
        index_path = os.path.join(CURRENT_DIR, "static", "index.html")
        with open(index_path, encoding="utf-8") as fh:
            html = fh.read()
        for dd_id in (
            'id="edit_customer_dropdown"',
            'id="custom_customer_dropdown"',
            'id="filterCustomer_dropdown"',
            'id="vehtype_dropdown"',
            'id="goods_dropdown"',
            'id="dept_dropdown"',
            'id="counter_dropdown"',
            'id="product_type_dropdown"',
        ):
            self.assertIn(dd_id, html)
        self.assertNotIn('list="manifestCustomerList"', html)
        self.assertNotIn('list="batchCustomerDatalist"', html)
        self.assertNotIn("filtered.slice(0, 7)", html)
        self.assertIn("positionDropdownWeb", html)
        self.assertIn("_suppressDropdownOpen", html)

    def test_extract_handwriting_logs_gemini_diagnostics_on_json_error(self):
        auth = self.enterContext(test_session())
        from starlette.datastructures import FormData, Headers, UploadFile
        from PIL import Image, ImageDraw
        from fastapi import HTTPException
        import asyncio
        import contextlib

        broken_json = '{\n  "document_title": "SENSITIVE_TITLE",\n  "is_valid_lr": true,\n  "document_type": "consignment_note",\n  "has_consignment_note": true,\n  "rejection_reason": "SECRET_TRUNCATED_TEXT'

        class _FakeFinishReason:
            name = "MAX_TOKENS"
            value = 2

        class _FakeCandidate:
            finish_reason = _FakeFinishReason()

        class _FakeUsage:
            prompt_token_count = 9100
            candidates_token_count = 8192
            total_token_count = 17292

        class _FakeResp:
            text = broken_json
            candidates = [_FakeCandidate()]
            usage_metadata = _FakeUsage()

        class _FakeModel:
            def __init__(self, *args, **kwargs):
                pass

            def generate_content(self, *args, **kwargs):
                return _FakeResp()

        class _FakeRequest:
            def __init__(self, upload):
                self._form = FormData([("file", upload), ("client_source", "web")])

            async def form(self):
                return self._form

            async def is_disconnected(self):
                return True

        img = Image.new("RGB", (120, 120), "white")
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 10, 110, 110], outline="black", width=3)
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        uf = UploadFile(io.BytesIO(buf.getvalue()), filename="diag_test.jpg", headers=Headers({"content-type": "image/jpeg"}))

        log_buf = io.StringIO()
        with (
            patch.object(main.genai, "GenerativeModel", _FakeModel),
            contextlib.redirect_stdout(log_buf),
        ):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(
                    main.extract_handwriting(
                        authorization=auth, request=_FakeRequest(uf),
                        file=uf,
                        user_mobile="9876543210",
                        user_name="Diag QA",
                        client_source="web",
                    )
                )
        self.assertEqual(ctx.exception.status_code, 500)
        self.assertIn("Unterminated string starting at: line 6 column 23", ctx.exception.detail)
        logs = log_buf.getvalue()
        self.assertIn("[Gemini Diag] json_parse_error", logs)
        self.assertIn("finish_reason=MAX_TOKENS(2)", logs)
        self.assertIn("output_tokens=8192", logs)
        self.assertIn("disconnected=True", logs)
        self.assertIn("err_line=6 err_col=23", logs)
        self.assertNotIn("SENSITIVE_TITLE", logs)
        self.assertNotIn("SECRET_TRUNCATED_TEXT", logs)


if __name__ == "__main__":
    unittest.main()
