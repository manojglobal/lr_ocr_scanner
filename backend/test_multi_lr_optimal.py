import asyncio
import io
import json
import os
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")
for _m in ("pymupdf.layout", "pymupdf4llm", "onnxruntime"):
    sys.modules.setdefault(_m, None)

import fitz  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from starlette.datastructures import UploadFile  # noqa: E402
from starlette.requests import Request  # noqa: E402

import main  # noqa: E402
from auth_test_helpers import test_session  # noqa: E402
from services import multi_lr_service  # noqa: E402


def _make_pdf(pages: list[str]) -> bytes:
    doc = fitz.open()
    for text in pages:
        p = doc.new_page()
        p.insert_text((50, 50), text)
    data = doc.tobytes()
    doc.close()
    return data


class _FakeModel:
    def __init__(self, responses: list[object]):
        self._responses = list(responses)
        self.calls: list[list[object]] = []
        self.configs: list[object] = []
        self.request_options: list[object] = []

    def generate_content(self, parts, generation_config=None, safety_settings=None, request_options=None):
        self.calls.append(list(parts))
        self.configs.append(generation_config)
        self.request_options.append(request_options)
        if not self._responses:
            raise RuntimeError("No fake response queued")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(text=item if isinstance(item, str) else json.dumps(item))


class TestOptimalMultiLrSplitting(unittest.TestCase):
    def test_01_triage_splits_two_lrs_even_with_blank_second_lr_number(self):
        fake = _FakeModel([{
            "pages": [
                {"page": 1, "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": 2, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 3, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 4, "is_consignment_note": True, "is_new_lr_start": True, "lr_number": ""},
                {"page": 5, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 6, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]
        }])
        groups = multi_lr_service.triage_pdf_lr_groups_gemini(
            model=fake,
            thumbnail_bytes_list=[b"img"] * 6,
            page_labels=[f"Page {i+1}" for i in range(6)],
            page_texts=[""] * 6,
            safety_settings={},
            to_gemini_schema_fn=main._to_gemini_compatible_schema,
            normalize_lr_fn=main._normalize_lr_candidate,
            clean_grno_fn=main._clean_grno,
        )
        self.assertEqual(
            groups,
            [
                {"lr_number": "34710", "page_indices": [0, 1, 2]},
                {"lr_number": "", "page_indices": [3, 4, 5]},
            ],
        )

    def test_02_triage_keeps_single_lr_multi_ewb_and_duplicate_copies_together(self):
        # Single LR with 2 invoices / 2 EWBs -> 1 group
        fake_single = _FakeModel([{
            "pages": [
                {"page": 1, "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": 2, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 3, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 4, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]
        }])
        groups_single = multi_lr_service.triage_pdf_lr_groups_gemini(
            model=fake_single,
            thumbnail_bytes_list=[b"img"] * 4,
            page_labels=[f"Page {i+1}" for i in range(4)],
            page_texts=[""] * 4,
            safety_settings={},
            to_gemini_schema_fn=main._to_gemini_compatible_schema,
            normalize_lr_fn=main._normalize_lr_candidate,
            clean_grno_fn=main._clean_grno,
        )
        self.assertEqual(len(groups_single), 1)
        self.assertEqual(groups_single[0]["page_indices"], [0, 1, 2, 3])

        # Duplicate copy of same LR even with is_new_lr_start=True -> merged into 1 group
        fake_dup = _FakeModel([{
            "pages": [
                {"page": 1, "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": 2, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 3, "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
            ]
        }])
        groups_dup = multi_lr_service.triage_pdf_lr_groups_gemini(
            model=fake_dup,
            thumbnail_bytes_list=[b"img"] * 3,
            page_labels=[f"Page {i+1}" for i in range(3)],
            page_texts=[""] * 3,
            safety_settings={},
            to_gemini_schema_fn=main._to_gemini_compatible_schema,
            normalize_lr_fn=main._normalize_lr_candidate,
            clean_grno_fn=main._clean_grno,
        )
        self.assertEqual(len(groups_dup), 1)
        self.assertEqual(groups_dup[0]["page_indices"], [0, 1, 2])

        # Verify leading supporting pages (invoice / EWB before the first LR) stay attached to the first LR
        fake_leading_single = _FakeModel([{
            "pages": [
                {"page": "1", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "2", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "3", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]
        }])
        groups_lead_single = multi_lr_service.triage_pdf_lr_groups_gemini(
            model=fake_leading_single,
            thumbnail_bytes_list=[b"img"] * 3,
            page_labels=[f"Page {i+1}" for i in range(3)],
            page_texts=[""] * 3,
            safety_settings={},
            to_gemini_schema_fn=main._to_gemini_compatible_schema,
            normalize_lr_fn=main._normalize_lr_candidate,
            clean_grno_fn=main._clean_grno,
        )
        self.assertEqual(len(groups_lead_single), 1)
        self.assertEqual(groups_lead_single[0]["page_indices"], [0, 1, 2])
        self.assertEqual(groups_lead_single[0]["lr_number"], "34710")

        # Leading invoice + LR 1 + EWB 1 + LR 2 + EWB 2 -> 2 groups, leading page stays with LR 1
        fake_leading_two = _FakeModel([{
            "pages": [
                {"page": "1", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "2", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "3", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "4", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34711"},
                {"page": "5", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]
        }])
        groups_lead_two = multi_lr_service.triage_pdf_lr_groups_gemini(
            model=fake_leading_two,
            thumbnail_bytes_list=[b"img"] * 5,
            page_labels=[f"Page {i+1}" for i in range(5)],
            page_texts=[""] * 5,
            safety_settings={},
            to_gemini_schema_fn=main._to_gemini_compatible_schema,
            normalize_lr_fn=main._normalize_lr_candidate,
            clean_grno_fn=main._clean_grno,
        )
        self.assertEqual(
            groups_lead_two,
            [
                {"lr_number": "34710", "page_indices": [0, 1, 2]},
                {"lr_number": "34711", "page_indices": [3, 4]},
            ],
        )

        # E-Way Bill text hints must come ONLY from dedicated E-Way Bill pages ("e-Way Bill System")
        hints_with_ewb = main._extract_ewb_hints_from_page_texts([
            "CONSIGNMENT NOTE No 34710 E-Way Bill No: 999999999999",
            "TAX INVOICE Inv 101 Ref 888888888888 E-Way Bill No: 777777777777",
            "e-Way Bill System\nE-Way Bill No: 182655050363\nValid Upto: 31/12/2026",
        ])
        self.assertEqual(hints_with_ewb, ["182655050363"])

        hints_no_ewb_page = main._extract_ewb_hints_from_page_texts([
            "CONSIGNMENT NOTE No 34710 E-Way Bill No: 999999999999",
            "TAX INVOICE Inv 101 Ref 888888888888 E-Way Bill No: 777777777777",
        ])
        self.assertEqual(hints_no_ewb_page, [])

        hints_consolidated = main._extract_ewb_hints_from_page_texts([
            "Consolidated E-Way Bill\nConsolidated E-Way Bill No.: 1290685346\nItem Details\n102564716297 142564716299",
        ])
        self.assertEqual(hints_consolidated, ["102564716297", "142564716299"])

        # Prompt must enforce Priority 1 (E-Way Bill page first) and Priority 2 (LR fallback only if absent)
        self.assertIn("PRIORITY 1 — DEDICATED E-WAY BILL PAGE PRESENT", main.MULTI_DOCUMENT_CONSIGNMENT_RULE)
        self.assertIn("PRIORITY 2 — NO DEDICATED E-WAY BILL PAGE ATTACHED", main.MULTI_DOCUMENT_CONSIGNMENT_RULE)

    def test_03_triage_failure_returns_none_for_safe_fallback(self):
        fake_err = _FakeModel([RuntimeError("timeout")])
        res = multi_lr_service.triage_pdf_lr_groups_gemini(
            model=fake_err,
            thumbnail_bytes_list=[b"img", b"img"],
            page_labels=["Page 1", "Page 2"],
            page_texts=["", ""],
            safety_settings={},
            to_gemini_schema_fn=main._to_gemini_compatible_schema,
            normalize_lr_fn=main._normalize_lr_candidate,
            clean_grno_fn=main._clean_grno,
        )
        self.assertIsNone(res)

        # Runaway 65,504-digit unquoted integer must NOT raise ValueError and must safely skip invalid page
        giant_json = '{"pages": [{"page": ' + ('1' * 65504) + ', "is_consignment_note": true}]}'
        fake_giant = _FakeModel([giant_json])
        res_giant = multi_lr_service.triage_pdf_lr_groups_gemini(
            model=fake_giant,
            thumbnail_bytes_list=[b"img", b"img"],
            page_labels=["Page 1", "Page 2"],
            page_texts=["", ""],
            safety_settings={},
            to_gemini_schema_fn=main._to_gemini_compatible_schema,
            normalize_lr_fn=main._normalize_lr_candidate,
            clean_grno_fn=main._clean_grno,
        )
        self.assertIsNone(res_giant)
        self.assertEqual(fake_giant.configs[0].max_output_tokens, 1024)
        self.assertEqual(fake_giant.request_options[0], {"timeout": 20})
        self.assertEqual(
            main._to_gemini_compatible_schema(multi_lr_service.MultiLrTriageResponse)["properties"]["pages"]["items"]["properties"]["page"]["type"],
            "string",
        )

        # Missing page(s) (len(page_info) < n_pages) must return None so fallback runs
        fake_missing = _FakeModel([{
            "pages": [
                {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "2", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]
        }])
        self.assertIsNone(
            multi_lr_service.triage_pdf_lr_groups_gemini(
                model=fake_missing,
                thumbnail_bytes_list=[b"img"] * 4,
                page_labels=[f"Page {i+1}" for i in range(4)],
                page_texts=[""] * 4,
                safety_settings={},
                to_gemini_schema_fn=main._to_gemini_compatible_schema,
                normalize_lr_fn=main._normalize_lr_candidate,
                clean_grno_fn=main._clean_grno,
            )
        )

        # Extra/duplicate page count (e.g. 3/2) must return None
        fake_extra = _FakeModel([{
            "pages": [
                {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "2", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "2", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]
        }])
        self.assertIsNone(
            multi_lr_service.triage_pdf_lr_groups_gemini(
                model=fake_extra,
                thumbnail_bytes_list=[b"img"] * 2,
                page_labels=["Page 1", "Page 2"],
                page_texts=["", ""],
                safety_settings={},
                to_gemini_schema_fn=main._to_gemini_compatible_schema,
                normalize_lr_fn=main._normalize_lr_candidate,
                clean_grno_fn=main._clean_grno,
            )
        )

        # Duplicate page number with same total length (page_info < n_pages) must return None
        fake_dup = _FakeModel([{
            "pages": [
                {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
            ]
        }])
        self.assertIsNone(
            multi_lr_service.triage_pdf_lr_groups_gemini(
                model=fake_dup,
                thumbnail_bytes_list=[b"img"] * 2,
                page_labels=["Page 1", "Page 2"],
                page_texts=["", ""],
                safety_settings={},
                to_gemini_schema_fn=main._to_gemini_compatible_schema,
                normalize_lr_fn=main._normalize_lr_candidate,
                clean_grno_fn=main._clean_grno,
            )
        )

        # MAX_TOKENS finish reason (string or enum int 2) must return None
        class _MaxTokModel:
            def __init__(self, reason):
                self._reason = reason

            def generate_content(self, *_a, **_kw):
                return SimpleNamespace(
                    text=json.dumps({
                        "pages": [
                            {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                            {"page": "2", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                        ]
                    }),
                    candidates=[SimpleNamespace(finish_reason=self._reason)],
                )

        for reason in ("MAX_TOKENS", 2):
            self.assertIsNone(
                multi_lr_service.triage_pdf_lr_groups_gemini(
                    model=_MaxTokModel(reason),
                    thumbnail_bytes_list=[b"img"] * 2,
                    page_labels=["Page 1", "Page 2"],
                    page_texts=["", ""],
                    safety_settings={},
                    to_gemini_schema_fn=main._to_gemini_compatible_schema,
                    normalize_lr_fn=main._normalize_lr_candidate,
                    clean_grno_fn=main._clean_grno,
                )
            )

    def test_04_process_multi_lr_uses_precomputed_groups_in_parallel_and_keeps_order(self):
        pdf_bytes = _make_pdf(["p1", "p2", "p3", "p4"])
        active_now = 0
        peak_concurrency = 0
        called_names: list[str] = []

        async def _fake_extract(split_bytes: bytes, split_name: str):
            nonlocal active_now, peak_concurrency
            called_names.append(split_name)
            active_now += 1
            peak_concurrency = max(peak_concurrency, active_now)
            try:
                # Delay group 1 longer than group 2 to prove ordering is preserved by group index
                await asyncio.sleep(0.08 if "34710" in split_name else 0.01)
                lr = "34710" if "34710" in split_name else "34711"
                return main.ParsedDocument(
                    document_title=f"LR {lr}",
                    data={"grno (*)": lr},
                    key_value_pairs=[],
                    confidence_notes="",
                )
            finally:
                active_now -= 1

        fake_audit = SimpleNamespace(
            save_uploaded_lr_document=lambda file_bytes, original_filename, lr_no: ("orig.pdf", "/tmp/orig.pdf")
        )
        fake_lifecycle = SimpleNamespace(
            record_file_creation=lambda **kw: {"file_id": kw["file_id"]},
            get_metadata_by_id=lambda fid: {"file_id": fid},
        )

        with patch.object(multi_lr_service, "detect_lr_page_groups_gemini", side_effect=AssertionError("Must not re-group")):
            resp = asyncio.run(
                multi_lr_service.process_multi_lr_pdf(
                    raw_pdf_bytes=pdf_bytes,
                    original_filename="combined.pdf",
                    pdf_page_count=4,
                    preview_bytes_list=[b"img"] * 4,
                    page_labels=["Page 1", "Page 2", "Page 3", "Page 4"],
                    page_texts=["", "", "", ""],
                    page_lr_entries=None,
                    model=object(),
                    safety_settings={},
                    to_gemini_schema_fn=main._to_gemini_compatible_schema,
                    normalize_lr_fn=main._normalize_lr_candidate,
                    clean_grno_fn=main._clean_grno,
                    actor={"user_id": "u1", "user_mobile": "9876543210", "user_name": "QA"},
                    audit_snapshot_mod=fake_audit,
                    file_lifecycle_mod=fake_lifecycle,
                    extract_single_pdf_fn=_fake_extract,
                    precomputed_groups=[
                        {"lr_number": "34710", "page_indices": [0, 1]},
                        {"lr_number": "34711", "page_indices": [2, 3]},
                    ],
                )
            )

        self.assertIsInstance(resp, JSONResponse)
        body = json.loads(resp.body.decode("utf-8"))
        self.assertTrue(body["multi_lr"])
        self.assertEqual(body["lr_count"], 2)
        self.assertEqual(peak_concurrency, 2)
        self.assertEqual([d["data"]["grno (*)"] for d in body["documents"]], ["34710", "34711"])
        self.assertEqual([d["group_index"] for d in body["documents"]], [0, 1])

    def test_05_extract_handwriting_triage_skips_wasted_full_ocr_and_adds_ewb_hint(self):
        pdf_bytes = _make_pdf([
            "CONSIGNMENT NOTE Copy A",
            "TAX INVOICE A",
            "E-Way Bill No: 182655050363",
            "CONSIGNMENT NOTE Copy B",
            "TAX INVOICE B",
            "E-Way Bill No: 132655049158",
        ])

        triage_resp = {
            "pages": [
                {"page": 1, "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": 2, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 3, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 4, "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34711"},
                {"page": 5, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": 6, "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]
        }

        def _ocr_resp(lr_no: str, ewb_no: str):
            return {
                "is_valid_lr": True,
                "has_consignment_note": True,
                "has_multiple_different_lrs": False,
                "document_type": "consignment_note",
                "document_title": f"LR {lr_no}",
                "rejection_reason": "",
                "detected_lr_numbers": [lr_no],
                "page_lr_entries": [],
                "key_value_pairs": [
                    {"key": "grno (*)", "value": lr_no},
                    {"key": "LR No *", "value": lr_no},
                    {"key": "grdt *", "value": "23-12-2026"},
                    {"key": "cngr *", "value": "HIMALAYA WELLNESS COMPANY"},
                    {"key": "cnge *", "value": "HIMALAYA WELLNESS COMPANY"},
                    {"key": "Vehicle No *", "value": "KA52A5353"},
                    {"key": "ewaybillno", "value": ewb_no},
                ],
                "confidence_notes": "",
            }

        model_calls: list[str] = []

        class _DispatchModel:
            def __init__(self, _name):
                pass

            def generate_content(self, parts, generation_config=None, safety_settings=None, request_options=None):
                joined = " ".join(p for p in parts if isinstance(p, str))
                if "TASK: Classify ONLY these" in joined:
                    model_calls.append("triage_chunk")
                    if "[1, 2, 3]" in joined:
                        return SimpleNamespace(text=json.dumps({
                            "pages": [
                                {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                                {"page": "2", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                                {"page": "3", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                            ]
                        }))
                    if "[4, 5, 6]" in joined:
                        return SimpleNamespace(text=json.dumps({
                            "pages": [
                                {"page": "4", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34711"},
                                {"page": "5", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                                {"page": "6", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                            ]
                        }))
                if "182655050363" in joined:
                    model_calls.append("ocr_34710")
                    return SimpleNamespace(text=json.dumps(_ocr_resp("34710", "182655050363")))
                if "132655049158" in joined:
                    model_calls.append("ocr_34711")
                    return SimpleNamespace(text=json.dumps(_ocr_resp("34711", "132655049158")))
                model_calls.append("unexpected_full_ocr")
                return SimpleNamespace(text=json.dumps(_ocr_resp("00000", "")))

        class _DummyReq:
            def __init__(self, uf):
                self._form = SimpleNamespace(
                    get=lambda k: "true" if k == "allow_multi_lr" else ("web" if k == "client_source" else None),
                    getlist=lambda k: [uf] if k == "file" else [],
                )
                self.cookies = {}
                self.headers = {}

            async def form(self):
                return self._form

            async def is_disconnected(self):
                return False

        async def _fake_ewb(data, **_kw):
            return data, {"status": "skipped", "updated_fields": []}

        uf = UploadFile(
            file=io.BytesIO(pdf_bytes),
            filename="two_lrs.pdf",
            headers={"content-type": "application/pdf"},
        )

        with test_session() as auth, \
             patch.object(main.genai, "GenerativeModel", _DispatchModel), \
             patch.object(multi_lr_service, "render_pdf_preview_bytes_sync", side_effect=AssertionError("Must not re-render PDF for triage")), \
             patch.object(multi_lr_service, "downscale_preview_bytes_sync", wraps=multi_lr_service.downscale_preview_bytes_sync) as downscale_mock, \
             patch.object(main.easywaybill_service, "enrich_ocr_result", _fake_ewb), \
             patch.object(main.audit_snapshot, "save_uploaded_lr_document", side_effect=lambda file_bytes, original_filename, lr_no: (f"saved_{lr_no}.pdf", f"/tmp/saved_{lr_no}.pdf")), \
             patch.object(main.file_lifecycle_service, "record_file_creation", side_effect=lambda **kw: {"file_id": kw.get("file_id") or "fid"}), \
             patch.object(main.file_lifecycle_service, "get_metadata_by_id", side_effect=lambda fid: {"file_id": fid}), \
             patch.object(main.user_cloud_service, "record_uploaded_lr", return_value=None):
            res = asyncio.run(
                main.extract_handwriting(
                    request=_DummyReq(uf),
                    file=uf,
                    client_source="web",
                    allow_multi_lr="true",
                    authorization=auth,
                )
            )
            self.assertEqual(downscale_mock.call_count, 1)
            self.assertIsNone(multi_lr_service.get_current_split_pages())

        self.assertIsInstance(res, JSONResponse)
        self.assertEqual(res.status_code, 200)
        body = json.loads(res.body.decode("utf-8"))
        self.assertTrue(body["multi_lr"])
        self.assertEqual(body["lr_count"], 2)
        self.assertEqual(sorted(model_calls), ["ocr_34710", "ocr_34711", "triage_chunk", "triage_chunk"])
        self.assertNotIn("unexpected_full_ocr", model_calls)

    def test_07_parallel_3page_chunk_triage_cases(self):
        seen_chunks: list[str] = []

        class _ChunkModel:
            def __init__(self, chunk_map):
                self._chunk_map = chunk_map

            def generate_content(self, parts, **kw):
                joined = " ".join(p for p in parts if isinstance(p, str))
                for key, val in self._chunk_map.items():
                    if f"[{key}]" in joined:
                        expected_pages = [p.strip() for p in key.split(",")]
                        gen_cfg = kw.get("generation_config")
                        if gen_cfg is not None:
                            from google.generativeai.types import generation_types
                            gc_dict = generation_types.to_generation_config_dict(gen_cfg)
                            root_s = gc_dict["response_schema"]
                            assert "pages" in list(root_s.required)
                            pages_s = root_s.properties["pages"]
                            assert pages_s.min_items == len(expected_pages), (pages_s.min_items, expected_pages)
                            assert pages_s.max_items == len(expected_pages), (pages_s.max_items, expected_pages)
                            assert set(pages_s.items.required) == {
                                "page",
                                "is_consignment_note",
                                "is_new_lr_start",
                                "is_ewaybill_page",
                                "lr_number",
                                "rotation_deg",
                            }
                            assert list(pages_s.items.properties["page"].enum) == expected_pages
                            assert list(pages_s.items.properties["rotation_deg"].enum) == ["0", "90", "180", "270"]
                        seen_chunks.append(key)
                        if isinstance(val, Exception):
                            raise val
                        return SimpleNamespace(text=json.dumps(val))
                raise AssertionError(f"Unexpected chunk prompt: {joined[:120]}")

        def _run(n_pages, chunk_map):
            seen_chunks.clear()
            return multi_lr_service.triage_pdf_chunks_parallel_gemini(
                model=_ChunkModel(chunk_map),
                thumbnail_bytes_list=[b"img"] * n_pages,
                page_labels=[f"Page {i + 1}" for i in range(n_pages)],
                page_texts=[""] * n_pages,
                safety_settings={},
                to_gemini_schema_fn=main._to_gemini_compatible_schema,
                normalize_lr_fn=main._normalize_lr_candidate,
                clean_grno_fn=main._clean_grno,
                chunk_size=3,
            )

        # Case 1: 6-page PDF splits into 2 parallel 3-page calls ([1, 2, 3] and [4, 5, 6])
        res_6 = _run(6, {
            "1, 2, 3": {"pages": [
                {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "2", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "3", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]},
            "4, 5, 6": {"pages": [
                {"page": "4", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34711"},
                {"page": "5", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "6", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]},
        })
        self.assertEqual(sorted(seen_chunks), ["1, 2, 3", "4, 5, 6"])
        self.assertEqual(res_6, [
            {"lr_number": "34710", "page_indices": [0, 1, 2]},
            {"lr_number": "34711", "page_indices": [3, 4, 5]},
        ])

        # Case 2: Blank 2nd LR after supporting pages still splits cleanly
        res_blank = _run(4, {
            "1, 2, 3": {"pages": [
                {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "2", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "3", "is_consignment_note": True, "is_new_lr_start": False, "lr_number": ""},
            ]},
            "4": {"pages": [
                {"page": "4", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]},
        })
        self.assertEqual(res_blank, [
            {"lr_number": "34710", "page_indices": [0, 1]},
            {"lr_number": "", "page_indices": [2, 3]},
        ])

        # Case 3: Leading invoice attaches to LR #1 (no false split)
        res_lead = _run(3, {
            "1, 2, 3": {"pages": [
                {"page": "1", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "2", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "3", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]},
        })
        self.assertEqual(res_lead, [{"lr_number": "34710", "page_indices": [0, 1, 2]}])

        # Case 4: Wrong page count inside one chunk (2/3) returns None safely
        res_bad = _run(6, {
            "1, 2, 3": {"pages": [
                {"page": "1", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34710"},
                {"page": "2", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]},
            "4, 5, 6": {"pages": [
                {"page": "4", "is_consignment_note": True, "is_new_lr_start": True, "lr_number": "34711"},
                {"page": "5", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
                {"page": "6", "is_consignment_note": False, "is_new_lr_start": False, "lr_number": ""},
            ]},
        })
        self.assertIsNone(res_bad)

    def test_06_save_recent_upload_web_preserves_multi_lr_metadata(self):
        html = (BACKEND_DIR / "static" / "index.html").read_text(encoding="utf-8")
        m = re.search(r"function saveRecentUploadWeb\([\s\S]*?renderPreviousUploadsWeb\(\);", html)
        self.assertIsNotNone(m)
        fn_body = m.group(0)
        for field in (
            "multi_lr_batch_id",
            "source_filename",
            "source_total_pages",
            "source_file_url",
            "source_saved_filename",
            "group_index",
            "group_count",
        ):
            self.assertIn(f"{field}:", fn_body)


if __name__ == "__main__":
    unittest.main()
