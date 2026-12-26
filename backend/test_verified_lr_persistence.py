import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi import HTTPException

import auth_service
import main
import user_cloud_service
from auth_test_helpers import test_session


class TestVerifiedLrPersistence(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.mkdtemp(prefix="bnf_cloud_persist_")
        self._orig_cloud_dir = user_cloud_service.CLOUD_DB_DIR
        user_cloud_service.CLOUD_DB_DIR = self._tmp_dir

    def tearDown(self):
        user_cloud_service.CLOUD_DB_DIR = self._orig_cloud_dir
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def _sample_verified_doc(self, doc_id="LR_TEST_001", lr_no="29356"):
        return {
            "id": doc_id,
            "filename": f"{lr_no}.pdf",
            "saved_filename": f"saved_{lr_no}.pdf",
            "is_verified": True,
            "isVerified": True,
            "current_version": 2,
            "editedAt": "2026-12-26T09:37:00.245Z",
            "createdAt": "2026-12-26T09:35:00.000Z",
            "data": {
                "grno (*)": lr_no,
                "LR No *": lr_no,
                "grdt *": "26-12-2026",
                "Customer Name *": "GLOBAL MARKETING",
                "is_verified": "true",
            },
        }

    def test_stale_user_id_in_cloud_db_reconciles_for_same_authenticated_mobile(self):
        """Reproduces exact live bug: cloud_db/<mobile>.json has old user_id while users.json has current id."""
        mobile = "8009970417"
        old_uid = "8c71b346"
        current_uid = "7d6f2e74"

        # Seed cloud_db/8009970417.json with stale user_id and verified LR
        db_path = os.path.join(self._tmp_dir, f"{mobile}.json")
        with open(db_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "user_mobile": mobile,
                    "user_id": old_uid,
                    "user_name": "maurya",
                    "active_batch": [self._sample_verified_doc("LR_1", "29356")],
                    "uploaded_lrs": [self._sample_verified_doc("LR_1", "29356")],
                    "generated_excels": [],
                    "dismissed_uploads": [],
                },
                f,
            )

        registered_users = {
            mobile: {"id": current_uid, "mobile": mobile, "name": "maurya", "role": "operator"}
        }
        with test_session(mobile=mobile, user_id=current_uid, name="maurya") as auth_hdr, \
             patch.object(auth_service, "get_user_by_mobile", side_effect=lambda m: registered_users.get(auth_service._clean_mobile(m))), \
             patch.object(auth_service, "get_all_users", return_value=registered_users):
            res = asyncio.run(main.get_user_cloud_storage(authorization=auth_hdr))

        self.assertTrue(res["success"])
        self.assertEqual(res["data"]["user_id"], current_uid)
        self.assertEqual(len(res["data"]["active_batch"]), 1)
        self.assertEqual(res["data"]["active_batch"][0]["id"], "LR_1")
        self.assertTrue(res["data"]["active_batch"][0]["is_verified"])

        # Verify persisted file on disk now holds reconciled user_id
        persisted = json.load(open(db_path, "r", encoding="utf-8"))
        self.assertEqual(persisted["user_id"], current_uid)

    def test_spoofed_or_foreign_user_id_still_rejected_with_403(self):
        """Strict ownership enforcement must NEVER allow spoofed or cross-user access."""
        mobile = "8009970417"
        real_uid = "7d6f2e74"
        other_uid = "99aa11bb"

        db_path = os.path.join(self._tmp_dir, f"{mobile}.json")
        with open(db_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "user_mobile": mobile,
                    "user_id": real_uid,
                    "user_name": "maurya",
                    "active_batch": [self._sample_verified_doc("LR_1", "29356")],
                    "uploaded_lrs": [],
                    "generated_excels": [],
                    "dismissed_uploads": [],
                },
                f,
            )

        # Case 1: Session carries spoofed user_id that does NOT match users.json
        registered_users = {
            mobile: {"id": real_uid, "mobile": mobile, "name": "maurya", "role": "operator"},
            "9111111111": {"id": other_uid, "mobile": "9111111111", "name": "Other", "role": "operator"},
        }
        with test_session(mobile=mobile, user_id="spoofed99", name="Intruder") as spoof_hdr, \
             patch.object(auth_service, "get_user_by_mobile", side_effect=lambda m: registered_users.get(auth_service._clean_mobile(m))), \
             patch.object(auth_service, "get_all_users", return_value=registered_users):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(main.get_user_cloud_storage(authorization=spoof_hdr))
            self.assertEqual(ctx.exception.status_code, 403)

        # Case 2: Different authenticated user gets only their own isolated cloud DB (0 of User A's LRs)
        with test_session(mobile="9111111111", user_id=other_uid, name="Other") as other_hdr, \
             patch.object(auth_service, "get_user_by_mobile", side_effect=lambda m: registered_users.get(auth_service._clean_mobile(m))), \
             patch.object(auth_service, "get_all_users", return_value=registered_users):
            other_res = asyncio.run(
                main.get_user_cloud_storage(user_mobile=mobile, user_id=real_uid, authorization=other_hdr)
            )
            self.assertTrue(other_res["success"])
            self.assertEqual(other_res["data"]["user_mobile"], "9111111111")
            self.assertEqual(other_res["data"]["active_batch"], [])

    def test_empty_or_partial_save_batch_cannot_wipe_existing_verified_lrs(self):
        mobile = "8009970417"
        uid = "7d6f2e74"
        doc_v1 = self._sample_verified_doc("LR_V1", "29356")
        doc_v2 = self._sample_verified_doc("LR_V2", "32602")

        # 1. Save two verified LRs
        ok = user_cloud_service.save_user_active_batch(mobile, [doc_v1, doc_v2], user_id=uid, user_name="maurya")
        self.assertTrue(ok)

        # 2. Unhydrated client sends empty [] -> both verified LRs MUST remain intact
        user_cloud_service.save_user_active_batch(mobile, [], user_id=uid, user_name="maurya")
        data = user_cloud_service.get_user_cloud_data(mobile, user_id=uid)
        ids = {d["id"] for d in data["active_batch"]}
        self.assertEqual(ids, {"LR_V1", "LR_V2"})

        # 3. Partially hydrated client sends only 1 new unverified LR -> existing verified LRs preserved
        unverified_doc = {
            "id": "LR_NEW_UNVER",
            "filename": "32754.pdf",
            "saved_filename": "saved_32754.pdf",
            "is_verified": False,
            "pending_verification": True,
            "data": {"grno (*)": "32754"},
        }
        user_cloud_service.save_user_active_batch(mobile, [unverified_doc], user_id=uid, user_name="maurya")
        data = user_cloud_service.get_user_cloud_data(mobile, user_id=uid)
        ids = {d["id"] for d in data["active_batch"]}
        self.assertEqual(ids, {"LR_V1", "LR_V2", "LR_NEW_UNVER"})

    def test_explicit_delete_and_clear_all_still_remove_verified_lrs(self):
        mobile = "8009970417"
        uid = "7d6f2e74"
        doc_v1 = self._sample_verified_doc("LR_V1", "29356")
        doc_v2 = self._sample_verified_doc("LR_V2", "32602")

        user_cloud_service.save_user_active_batch(mobile, [doc_v1, doc_v2], user_id=uid, user_name="maurya")

        # Explicit delete of LR_V1
        del_res = user_cloud_service.delete_user_lr_record(mobile, ["LR_V1", "saved_29356.pdf"], user_id=uid)
        self.assertTrue(del_res["success"])
        self.assertEqual(del_res["removed_from_active"], 1)

        # Subsequent save-batch with [doc_v2] must NOT resurrect LR_V1
        user_cloud_service.save_user_active_batch(mobile, [doc_v2], user_id=uid, user_name="maurya")
        data = user_cloud_service.get_user_cloud_data(mobile, user_id=uid)
        self.assertEqual([d["id"] for d in data["active_batch"]], ["LR_V2"])

        # Explicit Clear All removes remaining verified LRs from active_batch
        clr_res = user_cloud_service.clear_user_cloud_database(mobile, user_id=uid, clear_history=False)
        self.assertTrue(clr_res["success"])
        data = user_cloud_service.get_user_cloud_data(mobile, user_id=uid)
        self.assertEqual(data["active_batch"], [])

    def test_logout_and_relogin_with_new_token_preserves_verified_lrs(self):
        mobile = "8009970417"
        uid = "7d6f2e74"
        doc_v1 = self._sample_verified_doc("LR_SESSION_1", "33001")
        registered_users = {
            mobile: {"id": uid, "mobile": mobile, "name": "maurya", "role": "operator"}
        }

        # Session 1: Save verified LR
        with test_session(mobile=mobile, user_id=uid, name="maurya") as auth_hdr_1, \
             patch.object(auth_service, "get_user_by_mobile", side_effect=lambda m: registered_users.get(auth_service._clean_mobile(m))), \
             patch.object(auth_service, "get_all_users", return_value=registered_users):
            save_res = asyncio.run(
                main.save_user_cloud_batch(
                    req=main.SaveUserCloudBatchRequest(documents=[doc_v1], user_mobile=mobile, user_id=uid),
                    authorization=auth_hdr_1,
                )
            )
            self.assertTrue(save_res["success"])

        # Session 2 (after logout + fresh login token): Verified LR is still hydrated
        with test_session(mobile=mobile, user_id=uid, name="maurya") as auth_hdr_2, \
             patch.object(auth_service, "get_user_by_mobile", side_effect=lambda m: registered_users.get(auth_service._clean_mobile(m))), \
             patch.object(auth_service, "get_all_users", return_value=registered_users):
            get_res = asyncio.run(main.get_user_cloud_storage(authorization=auth_hdr_2))
            self.assertTrue(get_res["success"])
            self.assertEqual(len(get_res["data"]["active_batch"]), 1)
            self.assertEqual(get_res["data"]["active_batch"][0]["id"], "LR_SESSION_1")
            self.assertTrue(get_res["data"]["active_batch"][0]["is_verified"])

    def test_web_index_html_persistence_and_logout_flush_contracts(self):
        html_path = os.path.join(CURRENT_DIR, "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()

        # 1. Startup cleanup preserves user-scoped verified backup & completed IDs
        self.assertIn("k.startsWith('bnf_verified_batch_backup_')", html)
        self.assertIn("k.startsWith('bnf_completed_lr_ids_')", html)

        # 2. Immediate flush on Save & Verify
        self.assertIn("saveUserBatches({ immediate: true });", html)

        # 3. Async logout flushes cloud sync BEFORE calling /api/auth/logout
        self.assertIn("async function logoutUser()", html)
        logout_idx = html.index("async function logoutUser()")
        logout_slice = html[logout_idx:logout_idx + 1800]
        self.assertIn("syncUserBatchToCloud({", logout_slice)
        self.assertLess(
            logout_slice.index("syncUserBatchToCloud({"),
            logout_slice.index("/api/auth/logout"),
            "Web logout must flush verified LRs to cloud BEFORE revoking session token",
        )

        # 4. Page refresh/exit flush handlers with keepalive
        self.assertIn("window.addEventListener('pagehide', flushBatchOnPageExit)", html)
        self.assertIn("window.addEventListener('beforeunload', flushBatchOnPageExit)", html)
        self.assertIn("keepalive: Boolean(keepalive)", html)

        # 5. Unhydrated empty batch overwrite guard
        self.assertIn("if (!hasHydratedCloudBatchForUser && payload.documents.length === 0)", html)


if __name__ == "__main__":
    unittest.main()
