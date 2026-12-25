"""Isolated regression tests for original multi-LR PDF ownership registration."""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import fitz
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.modules.setdefault("pymupdf.layout", None)
sys.modules.setdefault("pymupdf4llm", None)
sys.modules.setdefault("onnxruntime", None)

os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")

import audit_snapshot
import file_lifecycle_service
import main as backend_main
import user_cloud_service
from auth_test_helpers import test_session
from services import multi_lr_service


def _make_pdf_bytes(page_texts: list[str]) -> bytes:
    doc = fitz.open()
    try:
        for text in page_texts:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        return doc.tobytes()
    finally:
        doc.close()


def _fake_gemini_response(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(text=json.dumps(payload), candidates=[], usage_metadata=None)


class TestMultiLrOriginalOwnership(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = self._tmp.name
        self.upload_dir = os.path.join(root, "upload_LR")
        self.snap_dir = os.path.join(root, "snapshots_excel")
        self.meta_dir = os.path.join(root, "metadata")
        self.cloud_dir = os.path.join(root, "cloud_db")
        for d in (self.upload_dir, self.snap_dir, self.meta_dir, self.cloud_dir):
            os.makedirs(d, exist_ok=True)
        self.registry_file = os.path.join(self.meta_dir, "file_metadata_registry.json")
        self.audit_log_file = os.path.join(self.meta_dir, "export_audit_log.json")

        self._patches = [
            patch.object(audit_snapshot, "UPLOAD_LR_DIR", self.upload_dir),
            patch.object(audit_snapshot, "SNAPSHOTS_EXCEL_DIR", self.snap_dir),
            patch.object(audit_snapshot, "SNAPSHOTS_DIR", self.snap_dir),
            patch.object(audit_snapshot, "AUDIT_LOG_FILE", self.audit_log_file),
            patch.object(file_lifecycle_service, "UPLOAD_LR_DIR", self.upload_dir),
            patch.object(file_lifecycle_service, "SNAPSHOTS_DIR", self.snap_dir),
            patch.object(file_lifecycle_service, "METADATA_DIR", self.meta_dir),
            patch.object(file_lifecycle_service, "REGISTRY_FILE", self.registry_file),
            patch.object(file_lifecycle_service, "LEGACY_REGISTRY_FILE", self.registry_file),
            patch.object(file_lifecycle_service, "apply_exiftool_metadata_async", lambda *a, **kw: None),
            patch.object(user_cloud_service, "CLOUD_DB_DIR", self.cloud_dir),
            patch.object(backend_main, "UPLOAD_LR_DIR", self.upload_dir),
            patch.object(backend_main, "UPLOADS_DIR", self.upload_dir),
            patch.object(backend_main, "SNAPSHOTS_EXCEL_DIR", self.snap_dir),
            patch.object(
                backend_main.easywaybill_service,
                "enrich_ocr_result",
                side_effect=self._noop_ewb,
            ),
        ]
        for p in self._patches:
            p.start()
        self.client = TestClient(backend_main.app)

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    @staticmethod
    async def _noop_ewb(data, **_kwargs):
        return data, {"status": "missing_number", "updated_fields": [], "ewaybill_items": []}

    def _single_lr_gemini_payload(self, lr_no: str) -> dict:
        return {
            "document_title": f"LR {lr_no}",
            "is_valid_lr": True,
            "has_consignment_note": True,
            "has_parties_or_movement": True,
            "has_multiple_different_lrs": False,
            "detected_lr_numbers": [lr_no],
            "page_lr_entries": [{"page": 1, "is_consignment_note": True, "lr_number": lr_no}],
            "document_type": "consignment_note",
            "rejection_reason": "",
            "key_value_pairs": [
                {"key": "LR No *", "value": lr_no},
                {"key": "grdt", "value": "12-10-2026"},
                {"key": "cngr *", "value": "ABC Consignor"},
                {"key": "cnge *", "value": "XYZ Consignee"},
            ],
            "confidence_notes": "test",
        }

    def test_multi_lr_upload_registers_owner_and_enforces_snapshot_access(self) -> None:
        pdf_bytes = _make_pdf_bytes([
            "CONSIGNMENT NOTE No: 34710\nFrom: Bangalore\nTo: Pune",
            "CONSIGNMENT NOTE No: 34711\nFrom: Bangalore\nTo: Mumbai",
        ])

        gemini_calls = 0

        def _fake_generate(parts, **_kwargs):
            nonlocal gemini_calls
            gemini_calls += 1
            prompt_head = str(parts[0])
            if "MULTIPLE distinct" in prompt_head:
                return _fake_gemini_response({
                    "groups": [
                        {"lr_number": "34710", "pages": [1]},
                        {"lr_number": "34711", "pages": [2]},
                    ]
                })
            # Split PDF calls contain page 1 only; infer LR number from split filename or call order
            return _fake_gemini_response(
                self._single_lr_gemini_payload("34710" if gemini_calls == 2 else "34711")
            )

        fake_model = SimpleNamespace(generate_content=_fake_generate)

        with patch.object(backend_main.genai, "GenerativeModel", return_value=fake_model), \
             test_session(mobile="9111111111", user_id="owner-1", name="Owner User") as owner_auth:
            resp = self.client.post(
                "/extract-handwriting",
                files={"file": ("shipment_two_lrs.pdf", pdf_bytes, "application/pdf")},
                data={"allow_multi_lr": "true"},
                headers={"Authorization": owner_auth},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertTrue(body["multi_lr"])
            self.assertEqual(body["lr_count"], 2)

            batch_id = body["batch_id"]
            src_name = body["source_saved_filename"]
            src_url = body["source_file_url"]
            self.assertEqual(src_url, f"/snapshots/{src_name}")

            # Verify lifecycle metadata registry entry on disk
            entry = file_lifecycle_service.get_metadata_by_id(batch_id)
            self.assertIsNotNone(entry)
            self.assertEqual(entry["file_id"], batch_id)
            self.assertEqual(entry["file_name"], src_name)
            self.assertEqual(entry["file_type"], "bilty_pdf")
            self.assertEqual(entry["user_id"], "owner-1")
            self.assertEqual(entry["user_mobile"], "9111111111")
            self.assertEqual(entry["created_by"], "Owner User")
            cm = entry["custom_meta"]
            self.assertTrue(cm["is_multi_lr_original"])
            self.assertEqual(cm["multi_lr_batch_id"], batch_id)
            self.assertEqual(cm["page_count"], 2)
            self.assertEqual(cm["saved_filename"], src_name)
            self.assertEqual(cm["original_filename"], "shipment_two_lrs.pdf")
            self.assertEqual(cm["user_id"], "owner-1")
            self.assertEqual(cm["user_mobile"], "9111111111")
            self.assertEqual(cm["created_by"], "Owner User")

            # Owner can open the original PDF through /snapshots/
            owner_get = self.client.get(src_url, headers={"Authorization": owner_auth})
            self.assertEqual(owner_get.status_code, 200, owner_get.text)
            self.assertEqual(owner_get.headers["content-type"], "application/pdf")
            self.assertEqual(owner_get.content, pdf_bytes)

        # Unauthenticated request is rejected
        unauth_get = self.client.get(src_url)
        self.assertEqual(unauth_get.status_code, 401)

        # Another authenticated user receives 403 Forbidden
        with test_session(mobile="9222222222", user_id="other-2", name="Other User") as other_auth:
            other_get = self.client.get(src_url, headers={"Authorization": other_auth})
            self.assertEqual(other_get.status_code, 403, other_get.text)

    def test_single_lr_pdf_remains_unchanged(self) -> None:
        pdf_bytes = _make_pdf_bytes(["CONSIGNMENT NOTE No: 55501\nFrom: Delhi\nTo: Jaipur"])
        fake_model = SimpleNamespace(
            generate_content=lambda *_a, **_kw: _fake_gemini_response(
                self._single_lr_gemini_payload("55501")
            )
        )
        with patch.object(backend_main.genai, "GenerativeModel", return_value=fake_model), \
             test_session(mobile="9111111111", user_id="owner-1", name="Owner User") as owner_auth:
            resp = self.client.post(
                "/extract-handwriting",
                files={"file": ("single_lr.pdf", pdf_bytes, "application/pdf")},
                data={"allow_multi_lr": "true"},
                headers={"Authorization": owner_auth},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertNotIn("multi_lr", body)
            self.assertIsNone(body.get("multi_lr_batch_id"))
            self.assertIsNone(body.get("source_file_url"))
            entries = file_lifecycle_service.get_all_metadata(include_deleted=True, limit=50)
            self.assertEqual(len(entries), 1)
            self.assertFalse((entries[0].get("custom_meta") or {}).get("is_multi_lr_original", False))

    def test_registration_failure_raises_cleans_up_and_returns_500(self) -> None:
        pdf_bytes = _make_pdf_bytes([
            "CONSIGNMENT NOTE No: 34720\nFrom: Bangalore\nTo: Pune",
            "CONSIGNMENT NOTE No: 34721\nFrom: Bangalore\nTo: Mumbai",
        ])

        def _fake_generate(parts, **_kwargs):
            return _fake_gemini_response({
                "groups": [
                    {"lr_number": "34720", "pages": [1]},
                    {"lr_number": "34721", "pages": [2]},
                ]
            })

        fake_model = SimpleNamespace(generate_content=_fake_generate)

        # Case 1: record_file_creation raises explicitly
        with patch.object(file_lifecycle_service, "record_file_creation", side_effect=OSError("disk full")), \
             patch.object(backend_main.genai, "GenerativeModel", return_value=fake_model), \
             test_session(mobile="9111111111", user_id="owner-1", name="Owner User") as owner_auth:
            resp = self.client.post(
                "/extract-handwriting",
                files={"file": ("fail_reg.pdf", pdf_bytes, "application/pdf")},
                data={"allow_multi_lr": "true"},
                headers={"Authorization": owner_auth},
            )
            self.assertEqual(resp.status_code, 500, resp.text)
            self.assertEqual(resp.json().get("error_code"), "ORIGINAL_PDF_REGISTRATION_FAILED")
            # No orphaned original PDF left behind
            self.assertEqual(os.listdir(self.upload_dir), [])

        # Case 2: _save_registry silently fails to persist
        with patch.object(file_lifecycle_service, "_save_registry", return_value=None):
            with self.assertRaises(RuntimeError):
                multi_lr_service._save_original_pdf_sync(
                    raw_pdf_bytes=pdf_bytes,
                    original_filename="silent_fail.pdf",
                    batch_id="MB_TEST_SILENT",
                    actor={"user_id": "owner-1", "user_mobile": "9111111111", "user_name": "Owner User"},
                    total_pages=2,
                    audit_snapshot_mod=audit_snapshot,
                    file_lifecycle_mod=file_lifecycle_service,
                )
            self.assertEqual(os.listdir(self.upload_dir), [])

        # Case 3: missing owner identity fails before writing file
        with self.assertRaises(RuntimeError):
            multi_lr_service._save_original_pdf_sync(
                raw_pdf_bytes=pdf_bytes,
                original_filename="no_owner.pdf",
                batch_id="MB_TEST_NOOWNER",
                actor={},
                total_pages=2,
                audit_snapshot_mod=audit_snapshot,
                file_lifecycle_mod=file_lifecycle_service,
            )
        self.assertEqual(os.listdir(self.upload_dir), [])


if __name__ == "__main__":
    unittest.main()
