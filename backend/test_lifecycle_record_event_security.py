import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")
for _m in ("pymupdf.layout", "pymupdf4llm", "onnxruntime"):
    sys.modules.setdefault(_m, None)

import main  # noqa: E402


class TestLifecycleRecordEventSecurity(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.actor = {
            "user_id": "u_test_1",
            "user_mobile": "9999999999",
            "user_name": "Test User",
        }

    def test_01_create_action_rejected_with_400_and_never_copies_file(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as tf:
            tf.write("harmless-dummy-content")
            dummy_path = tf.name
        try:
            with mock.patch.object(main, "_require_authenticated_user", return_value=self.actor):
                with mock.patch.object(main.file_lifecycle_service, "record_file_creation") as rec_mock:
                    for bad_action in ("create", " CREATE ", "copy"):
                        resp = self.client.post(
                            "/api/files/metadata/record-event",
                            json={
                                "file_id_or_name": dummy_path,
                                "action": bad_action,
                            },
                        )
                        self.assertEqual(resp.status_code, 400, f"Expected 400 for action={bad_action!r}")
                        self.assertIn("Unsupported lifecycle action", resp.text)
                    rec_mock.assert_not_called()
        finally:
            if os.path.exists(dummy_path):
                os.remove(dummy_path)

    def test_02_edit_action_still_checks_ownership_and_succeeds(self):
        owned_meta = {"file_id": "fid_owned_123"}
        expected_entry = {"file_id": "fid_owned_123", "version": 2}
        with mock.patch.object(main, "_require_authenticated_user", return_value=self.actor):
            with mock.patch.object(main, "_require_owned_lifecycle_entry", return_value=owned_meta) as own_mock:
                with mock.patch.object(
                    main.file_lifecycle_service,
                    "record_file_edit",
                    return_value=expected_entry,
                ) as edit_mock:
                    resp = self.client.post(
                        "/api/files/metadata/record-event",
                        json={
                            "file_id_or_name": "fid_owned_123",
                            "action": "edit",
                            "details": "updated LR",
                            "new_data": {"GrNo": "12345"},
                        },
                    )
                    self.assertEqual(resp.status_code, 200)
                    body = resp.json()
                    self.assertTrue(body["success"])
                    self.assertEqual(body["action"], "edit")
                    self.assertEqual(body["entry"], expected_entry)
                    own_mock.assert_called_once_with("fid_owned_123", self.actor)
                    edit_mock.assert_called_once()

    def test_03_unauthenticated_request_is_rejected(self):
        resp = self.client.post(
            "/api/files/metadata/record-event",
            json={"file_id_or_name": "any_file", "action": "create"},
        )
        self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()
