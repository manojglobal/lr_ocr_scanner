import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import patch

import httpx
from fastapi import HTTPException
from starlette.datastructures import FormData, Headers, UploadFile

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

import auth_service
import main
from services import easywaybill_service


def _make_fake_jwt(exp_dt: datetime | None) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    payload_obj = {"sub": "tester", "iat": 1700000000}
    if exp_dt is not None:
        payload_obj["exp"] = int(exp_dt.timestamp())
    payload = base64.urlsafe_b64encode(json.dumps(payload_obj).encode()).decode().rstrip("=")
    return f"{header}.{payload}.sig"


def _make_config(
    *,
    enabled: bool = True,
    userid: str = "tester@bnf.local",
    password: str = "secret-pass",
    timeout_seconds: float = 5.0,
    refresh_margin_seconds: int = 300,
    auth_cooldown_seconds: int = 30,
    org_id_hint: str = "",
    gstin_hint: str = "",
) -> easywaybill_service.EasyWayBillConfig:
    return easywaybill_service.EasyWayBillConfig(
        enabled=enabled,
        base_url="https://mock.easywaybill.local/ezewb/v1",
        userid=userid,
        password=password,
        timeout_seconds=timeout_seconds,
        refresh_margin_seconds=refresh_margin_seconds,
        auth_cooldown_seconds=auth_cooldown_seconds,
        max_auth_failures_before_cooldown=3,
        org_id_hint=org_id_hint,
        gstin_hint=gstin_hint,
    )


def _sample_ewb_response(ewb_no: str = "181234567890", **overrides) -> dict:
    payload = {
        "ewbNo": int(ewb_no),
        "ewayBillDate": "08/10/2026 02:15:00 PM",
        "ewbDate": "08/10/2026 02:15:00 PM",
        "validUpto": "12/10/2026 11:59:00 PM",
        "docType": "INV",
        "docNo": "INV-2026-9988",
        "docDate": "08/10/2026",
        "fromGstin": "27AABCU9603R1ZM",
        "fromTrdName": "ACME LOGISTICS PVT LTD",
        "fromAddr1": "PLOT 42, MIDC INDUSTRIAL AREA",
        "fromAddr2": "TALOJA PHASE II",
        "fromPlace": "NAVI MUMBAI",
        "fromPincode": 410208,
        "toGstin": "29AAACB2894G1ZN",
        "toTrdName": "APEX PHARMA DISTRIBUTORS",
        "toAddr1": "NO 18, PEENYA STAGE 3",
        "toAddr2": "",
        "toPlace": "BENGALURU",
        "toPincode": 560058,
        "transMode": "1",
        "vehicleNo": "MH46BU5544",
        "vehicleDetails": [
            {
                "vehicleNo": "MH46BU5544",
                "transMode": "1",
                "enteredDate": "08/10/2026 02:30:00 PM",
                "canceled": False,
            }
        ],
        "optForMultivehicle": False,
        "totalValue": 100000,
        "totInvValue": 118000.5,
        "qrCode": "SENSITIVE_OR_RAW_QR_DATA",
        "barcode": "RAW_BARCODE",
    }
    payload.update(overrides)
    return payload


class _FakeWebRequest:
    def __init__(self, upload=None, client_source=None, headers=None, cookies=None):
        self.headers = headers or {}
        self.cookies = cookies or {}
        items = []
        if upload is not None:
            items.append(("file", upload))
        if client_source is not None:
            items.append(("client_source", client_source))
        self._form = FormData(items)

    async def form(self):
        return self._form


class TestEasyWayBillService(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.cache_path = os.path.join(self._tmp_dir.name, "ewb_cache.json")

    def tearDown(self):
        self._tmp_dir.cleanup()

    def _new_mgr(self) -> easywaybill_service.EasyWayBillSessionManager:
        return easywaybill_service.EasyWayBillSessionManager(cache_path=self.cache_path)

    # ------------------------------------------------------------------
    # 1. Authentication, Session Cache, JWT Expiry & Error Classification
    # ------------------------------------------------------------------
    def test_auth_flow_session_reuse_and_no_unnecessary_logins(self):
        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            calls.append((request.method, path, dict(request.url.params)))
            if path.endswith("/auth/initlogin"):
                body = json.loads(request.content.decode())
                self.assertEqual(body["userid"], "tester@bnf.local")
                return httpx.Response(
                    200,
                    json={
                        "status": 1,
                        "response": {
                            "token": "INIT_TOK_1",
                            "orgs": [{"orgId": 5001, "orgname": "Box N Freight"}],
                        },
                    },
                )
            if path.endswith("/auth/completelogin"):
                body = json.loads(request.content.decode())
                self.assertIn("orgid", body)
                self.assertEqual(body["orgid"], "5001")
                self.assertNotIn("userid", body)
                self.assertNotIn("password", body)
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if path.endswith("/org/getbusiness"):
                self.assertEqual(request.headers.get("Authorization"), f"Bearer {final_jwt}")
                return httpx.Response(
                    200,
                    json={
                        "status": 1,
                        "response": [{"gstn": "27AAICB1234F1Z2", "role": 0, "name": "Box N Freight"}],
                    },
                )
            if path.endswith("/ewb/data"):
                self.assertEqual(request.headers.get("Authorization"), f"Bearer {final_jwt}")
                self.assertEqual(request.url.params.get("ewbNo"), "181234567890")
                self.assertEqual(request.url.params.get("gstin"), "27AAICB1234F1Z2")
                return httpx.Response(
                    200,
                    json={"status": 1, "response": _sample_ewb_response("181234567890")},
                )
            return httpx.Response(404, json={"status": 0})

        async def _run():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                r1 = await easywaybill_service.fetch_ewaybill_details(
                    "181234567890", config=cfg, session_manager=mgr, client=client
                )
                r2 = await easywaybill_service.fetch_ewaybill_details(
                    "181234567890", config=cfg, session_manager=mgr, client=client
                )
                return r1, r2

        r1, r2 = asyncio.run(_run())
        self.assertTrue(r1["ok"])
        self.assertTrue(r2["ok"])
        # Only 1 initlogin, 1 completelogin, 1 getbusiness across 2 EWB lookups
        paths = [c[1].split("/ezewb/v1")[-1] for c in calls]
        self.assertEqual(
            paths,
            ["/auth/initlogin", "/auth/completelogin", "/org/getbusiness", "/ewb/data", "/ewb/data"],
        )
        # Ensure raw qrCode/barcode blobs are stripped
        self.assertNotIn("qrCode", r1["ewb_data"])
        self.assertNotIn("barcode", r1["ewb_data"])

    def test_proactive_jwt_expiry_renewal_uses_utc_exp(self):
        # JWT expiring within safety margin (120s < 300s) triggers proactive refresh on next lookup
        soon_expiring_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(seconds=120))
        fresh_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=3))
        login_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal login_count
            path = request.url.path
            if path.endswith("/auth/initlogin"):
                login_count += 1
                return httpx.Response(
                    200,
                    json={"status": 1, "response": {"token": "INIT", "orgs": [{"orgId": "77"}]}},
                )
            if path.endswith("/auth/completelogin"):
                tok = soon_expiring_jwt if login_count == 1 else fresh_jwt
                return httpx.Response(200, json={"status": 1, "response": {"token": tok}})
            if path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if path.endswith("/ewb/data"):
                return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response("181234567890")})
            return httpx.Response(404)

        async def _run():
            cfg = _make_config(refresh_margin_seconds=300)
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                await easywaybill_service.fetch_ewaybill_details(
                    "181234567890", config=cfg, session_manager=mgr, client=client
                )
                await easywaybill_service.fetch_ewaybill_details(
                    "181234567890", config=cfg, session_manager=mgr, client=client
                )

        asyncio.run(_run())
        self.assertEqual(login_count, 2)

    def test_401_retries_once_and_stops_on_second_401(self):
        jwt_v1 = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        jwt_v2 = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=6))
        login_round = 0
        ewb_tokens_seen = []

        def handler_recover(request: httpx.Request) -> httpx.Response:
            nonlocal login_round
            path = request.url.path
            if path.endswith("/auth/initlogin"):
                login_round += 1
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "9"}]}})
            if path.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": jwt_v1 if login_round == 1 else jwt_v2}})
            if path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if path.endswith("/ewb/data"):
                auth_hdr = request.headers.get("Authorization", "")
                ewb_tokens_seen.append(auth_hdr)
                if jwt_v1 in auth_hdr:
                    return httpx.Response(401, json={"status": 0, "message": "Invalid authentication token"})
                return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response("181234567890")})
            return httpx.Response(404)

        async def _run_recover():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_recover)) as client:
                return await easywaybill_service.fetch_ewaybill_details(
                    "181234567890", config=cfg, session_manager=mgr, client=client
                )

        res_ok = asyncio.run(_run_recover())
        self.assertTrue(res_ok["ok"])
        self.assertEqual(login_round, 2)
        self.assertEqual(len(ewb_tokens_seen), 2)

        # Second scenario: persistent 401 -> stops immediately after max 1 retry
        ewb_calls_always_401 = 0

        def handler_always_401(request: httpx.Request) -> httpx.Response:
            nonlocal ewb_calls_always_401
            path = request.url.path
            if path.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "9"}]}})
            if path.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": jwt_v2}})
            if path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if path.endswith("/ewb/data"):
                ewb_calls_always_401 += 1
                return httpx.Response(401, json={"status": 0, "message": "Invalid authentication token"})
            return httpx.Response(404)

        async def _run_fail():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_always_401)) as client:
                return await easywaybill_service.fetch_ewaybill_details(
                    "181234567890", config=cfg, session_manager=mgr, client=client
                )

        res_fail = asyncio.run(_run_fail())
        self.assertFalse(res_fail["ok"])
        self.assertEqual(res_fail["status"], "auth_error")
        self.assertEqual(ewb_calls_always_401, 2)

    def test_concurrent_requests_single_login_and_three_failure_cooldown(self):
        jwt_tok = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        init_calls = 0

        async def handler_concurrent(request: httpx.Request) -> httpx.Response:
            nonlocal init_calls
            path = request.url.path
            if path.endswith("/auth/initlogin"):
                init_calls += 1
                await asyncio.sleep(0.02)
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "11"}]}})
            if path.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
            if path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if path.endswith("/ewb/data"):
                return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response(request.url.params["ewbNo"])})
            return httpx.Response(404)

        async def _run_concurrent():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_concurrent)) as client:
                tasks = [
                    easywaybill_service.fetch_ewaybill_details(
                        f"18123456789{i}", config=cfg, session_manager=mgr, client=client
                    )
                    for i in range(5)
                ]
                return await asyncio.gather(*tasks)

        results = asyncio.run(_run_concurrent())
        self.assertEqual(init_calls, 1)
        self.assertTrue(all(r["ok"] for r in results))

        # 3 auth failures trigger 30s cooldown on 4th attempt
        fail_init_calls = 0

        def handler_bad_creds(request: httpx.Request) -> httpx.Response:
            nonlocal fail_init_calls
            fail_init_calls += 1
            return httpx.Response(
                200,
                json={"status": 0, "message": "Wrong credentials", "errorList": [{"field": "108"}]},
            )

        async def _run_cooldown():
            cfg = _make_config(userid="cooldown@bnf.local", auth_cooldown_seconds=30)
            mgr = easywaybill_service.EasyWayBillSessionManager(
                cache_path=os.path.join(self._tmp_dir.name, "cooldown_cache.json")
            )
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_bad_creds)) as client:
                outs = []
                for _ in range(5):
                    outs.append(
                        await easywaybill_service.fetch_ewaybill_details(
                            "181234567890", config=cfg, session_manager=mgr, client=client
                        )
                    )
                return outs

        outs = asyncio.run(_run_cooldown())
        self.assertEqual(fail_init_calls, 3)
        self.assertTrue(all(o["status"] == "auth_error" for o in outs))

    def test_stale_rejected_token_does_not_invalidate_new_session(self):
        cfg = _make_config()
        mgr = self._new_mgr()
        fresh_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        key = mgr._build_cache_key(cfg)
        mgr._session = {"token": fresh_jwt, "org_id": "1", "gstin": "27AAICB1234F1Z2", "expires_at": None}
        mgr._session_cache_key = key
        mgr._save_shared_cache(key, mgr._session)

        invalidated = mgr.invalidate_session_if_matching("OLD_STALE_TOKEN", cfg)
        self.assertFalse(invalidated)
        self.assertEqual(mgr._session["token"], fresh_jwt)

    def test_multiple_orgs_and_gstins_selection(self):
        cfg = _make_config()
        oid, err = easywaybill_service.select_organization(
            [{"orgId": 1, "orgname": "Alpha"}, {"orgId": 2, "orgname": "Beta"}],
            cfg,
            context={},
        )
        self.assertIsNone(oid)
        self.assertEqual(err, "organization_required")

        oid_single, err_single = easywaybill_service.select_organization([{"orgId": 42}], cfg)
        self.assertEqual(oid_single, "42")
        self.assertIsNone(err_single)

        gstn, gerr = easywaybill_service.select_business_gstin(
            [{"gstn": "27AAA1111A1Z1", "name": "Alpha"}, {"gstn": "29BBB2222B1Z2", "name": "Beta"}],
            cfg,
            context={},
        )
        self.assertIsNone(gstn)
        self.assertEqual(gerr, "gstin_required")

        gstn_ctx, gerr_ctx = easywaybill_service.select_business_gstin(
            [{"gstn": "27AAA1111A1Z1", "name": "Alpha"}, {"gstn": "29BBB2222B1Z2", "name": "Beta"}],
            cfg,
            context={"cngrgstno *": "29BBB2222B1Z2"},
        )
        self.assertEqual(gstn_ctx, "29BBB2222B1Z2")
        self.assertIsNone(gerr_ctx)

    def test_error_classifications_not_confused_with_not_found(self):
        jwt_tok = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        scenarios = [
            (httpx.Response(500, text="Internal Server Error"), "server_error"),
            (httpx.Response(403, json={"status": 0, "message": "Access denied"}), "access_denied"),
            (httpx.Response(429, json={"status": 0, "message": "Rate limit exceeded"}), "rate_limited"),
            (httpx.Response(200, json={"status": 0, "message": "No record found", "errorList": [{"field": "604"}]}), "not_found"),
            (httpx.Response(200, json={"status": 0, "message": "Unexpected gateway error"}), "server_error"),
            (httpx.Response(200, json={"status": 1, "response": _sample_ewb_response("999999999999")}), "server_error"),
            (httpx.Response(200, content=b"not-json"), "server_error"),
        ]

        for ewb_resp, expected_status in scenarios:
            def handler(request: httpx.Request, resp_to_send=ewb_resp) -> httpx.Response:
                p = request.url.path
                if p.endswith("/auth/initlogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
                if p.endswith("/auth/completelogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
                if p.endswith("/org/getbusiness"):
                    return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
                if p.endswith("/ewb/data"):
                    return resp_to_send
                return httpx.Response(404)

            async def _run():
                cfg = _make_config()
                mgr = self._new_mgr()
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    return await easywaybill_service.fetch_ewaybill_details(
                        "181234567890", config=cfg, session_manager=mgr, client=client
                    )

            out = asyncio.run(_run())
            self.assertFalse(out["ok"])
            self.assertEqual(out["status"], expected_status, f"Failed for {ewb_resp.text}")

    def test_timeout_and_network_error(self):
        jwt_tok = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))

        for exc_cls, expected in [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "network_error")]:
            def handler(request: httpx.Request, err_cls=exc_cls) -> httpx.Response:
                p = request.url.path
                if p.endswith("/auth/initlogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
                if p.endswith("/auth/completelogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
                if p.endswith("/org/getbusiness"):
                    return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
                raise err_cls("simulated failure", request=request)

            async def _run():
                cfg = _make_config()
                mgr = self._new_mgr()
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    return await easywaybill_service.fetch_ewaybill_details(
                        "181234567890", config=cfg, session_manager=mgr, client=client
                    )

            out = asyncio.run(_run())
            self.assertFalse(out["ok"])
            self.assertEqual(out["status"], expected)

    # ------------------------------------------------------------------
    # 2. Address Formatting & Direct Overwrite Enrichment Tests
    # ------------------------------------------------------------------
    def test_format_party_address_clean_and_preserves_plot_numbers(self):
        addr = easywaybill_service.format_party_address(
            "ACME LOGISTICS PVT LTD",
            "PLOT 42, MIDC",
            "PLOT 42, MIDC",  # exact duplicate ignored
            None,
            410208,
        )
        self.assertEqual(addr, "ACME LOGISTICS PVT LTD, PLOT 42, MIDC - 410208")
        self.assertNotIn("None", addr)
        self.assertNotIn("null", addr)

    def test_enrich_direct_overwrite_without_comparison_and_preserves_excluded_fields(self):
        jwt_tok = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))

        def handler(request: httpx.Request) -> httpx.Response:
            p = request.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            return httpx.Response(
                200,
                json={
                    "status": 1,
                    "response": _sample_ewb_response(
                        "181234567890",
                        toGstin="",  # missing in API -> retain OCR cngegstno
                    ),
                },
            )

        ocr_in = {
            "grno": "LR-501",
            "grdt": "07-10-2026",
            "grdt *": "07-10-2026",
            "Valid Up to *": "31-12-2030",  # Driver DL valid upto must NEVER change
            "Customer Name *": "Global Marketing",  # Must remain separate from Consignor
            "ewaybillno": "181234567890",
            "ewaybilldt": "08-10-2026",  # SAME value as API -> STILL included in updated_fields!
            "cngr *": "GARBAGE OCR TEXT",
            "cngegstno *": "29OLDOCR00001Z1",
            "orgrefcode": "BHIWANDI",
            "destrefcode": "BENGALURU HUB",
        }

        async def _run():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                full_res = await easywaybill_service.enrich_ocr_result(
                    ocr_in, config=cfg, session_manager=mgr, client=client
                )
                partial_res = await easywaybill_service.enrich_ocr_result(
                    ocr_in,
                    manual_fields={"Vehicle No *"},
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )
                return full_res, partial_res

        (enriched, meta), (partial_enriched, partial_meta) = asyncio.run(_run())
        self.assertEqual(meta["status"], "success")
        self.assertEqual(partial_meta["status"], "partial_success")
        self.assertNotIn("Vehicle No *", partial_meta["updated_fields"])
        self.assertEqual(enriched["grdt *"], "07-10-2026")
        self.assertEqual(enriched["Valid Up to *"], "31-12-2030")
        self.assertEqual(enriched["Customer Name *"], "Global Marketing")
        self.assertEqual(enriched["orgrefcode"], "BHIWANDI")
        self.assertEqual(enriched["destrefcode"], "BENGALURU HUB")
        # Direct overwrite uses ONLY fromTrdName / toTrdName (no street/khasra addresses)
        # Even when OCR already had same value (`ewaybilldt`), updated_fields includes it
        self.assertEqual(enriched["cngr *"], "ACME LOGISTICS PVT LTD")
        self.assertEqual(enriched["cnge *"], "APEX PHARMA DISTRIBUTORS")
        self.assertNotIn("MIDC", enriched["cngr *"])
        self.assertNotIn("PEENYA", enriched["cnge *"])
        self.assertIn("ewaybilldt", meta["updated_fields"])
        self.assertIn("cngr *", meta["updated_fields"])
        self.assertIn("cnge *", meta["updated_fields"])
        self.assertIn("cngrgstno *", meta["updated_fields"])
        self.assertIn("Valid Upto", meta["updated_fields"])
        self.assertIn("invoiceno", meta["updated_fields"])
        self.assertIn("invoiedt", meta["updated_fields"])
        self.assertIn("Vehicle No *", meta["updated_fields"])
        self.assertIn("valgoods", meta["updated_fields"])
        # Empty in API -> OCR value preserved and NOT in updated_fields
        self.assertNotIn("cngegstno *", meta["updated_fields"])
        self.assertEqual(enriched["cngegstno *"], "29OLDOCR00001Z1")
        # Status does not include removed comparison statuses
        self.assertNotIn("mismatch", easywaybill_service.STATUS_MESSAGES)
        self.assertNotIn("review_required", easywaybill_service.STATUS_MESSAGES)

    def test_missing_or_multiple_ewaybill_numbers_skip_all_http_calls(self):
        called = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(500)

        async def _run(ewb):
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    {"grno": "LR-1", "ewaybillno": ewb},
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )

        _, meta_missing = asyncio.run(_run(""))
        self.assertEqual(meta_missing["status"], "missing_number")
        self.assertFalse(called)

        _, meta_multi = asyncio.run(_run("181234567890, 181234567891"))
        self.assertEqual(meta_multi["status"], "invalid_number")
        self.assertFalse(called)

        _, meta_alpha = asyncio.run(_run("ABC-123"))
        self.assertEqual(meta_alpha["status"], "invalid_number")
        self.assertFalse(called)

    def test_any_numeric_length_ewaybill_number_hits_api(self):
        jwt_tok = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        seen_ewb_params = []

        def handler(request: httpx.Request) -> httpx.Response:
            p = request.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            seen_ewb_params.append(request.url.params.get("ewbNo"))
            return httpx.Response(
                200,
                json={"status": 1, "response": _sample_ewb_response("1290685346")},
            )

        async def _run():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    {"grno": "LR-29356", "ewaybillno": "1290685346"},
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )

        enriched, meta = asyncio.run(_run())
        self.assertEqual(seen_ewb_params, ["1290685346"])
        self.assertEqual(meta["status"], "success")
        self.assertEqual(enriched["ewaybillno"], "1290685346")
        self.assertEqual(enriched["cngr *"], "ACME LOGISTICS PVT LTD")

    def test_disabled_and_missing_credentials_return_safe_meta(self):
        async def _run_cases():
            disabled_cfg = _make_config(enabled=False)
            missing_pwd_cfg = _make_config(password="<ACTUAL_PASSWORD_FROM_SECURE_ENVIRONMENT>")
            res_dis = await easywaybill_service.enrich_ocr_result(
                {"grno": "LR-1", "ewaybillno": "181234567890"},
                config=disabled_cfg,
                session_manager=self._new_mgr(),
            )
            res_cred = await easywaybill_service.enrich_ocr_result(
                {"grno": "LR-1", "ewaybillno": "181234567890"},
                config=missing_pwd_cfg,
                session_manager=self._new_mgr(),
            )
            return res_dis, res_cred

        (data_dis, meta_dis), (data_cred, meta_cred) = asyncio.run(_run_cases())
        self.assertEqual(data_dis["grno"], "LR-1")
        self.assertEqual(meta_dis["status"], "disabled")
        self.assertEqual(meta_dis["ewaybill_no"], "181234567890")
        self.assertEqual(data_cred["grno"], "LR-1")
        self.assertEqual(meta_cred["status"], "auth_error")
        self.assertEqual(meta_cred["ewaybill_no"], "181234567890")

    def test_logs_never_expose_passwords_or_tokens(self):
        import contextlib
        import io

        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))
        secret_pwd = "SUPER_SECRET_EWB_PWD_987"

        def handler(request: httpx.Request) -> httpx.Response:
            p = request.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "INIT_SECRET_TOK", "orgs": [{"orgId": "9"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response("181234567890")})

        async def _run():
            cfg = _make_config(password=secret_pwd)
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    {"grno": "LR-LOG", "ewaybillno": "181234567890"},
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            asyncio.run(_run())
        out = buf.getvalue()
        self.assertIn("[EasyWayBill] Starting lookup for E-Way Bill No: 181234567890", out)
        self.assertIn("Calling API 1: POST", out)
        self.assertIn("Calling API 4: GET", out)
        self.assertNotIn(secret_pwd, out)
        self.assertNotIn("INIT_SECRET_TOK", out)
        self.assertNotIn(final_jwt, out)

    # ------------------------------------------------------------------
    # 3. FastAPI Endpoints, Excel Schema & Web Frontend Contract
    # ------------------------------------------------------------------
    def test_extract_handwriting_and_lookup_endpoint(self):
        from PIL import Image, ImageDraw

        buf = BytesIO()
        im = Image.new("RGB", (240, 120), "white")
        ImageDraw.Draw(im).text((10, 10), "LR-888 UNICHARM", fill="black")
        im.save(buf, format="JPEG")
        img_bytes = buf.getvalue()

        fake_ocr_json = json.dumps({
            "is_valid_lr": True,
            "has_consignment_note": True,
            "document_type": "consignment_note",
            "has_parties_or_movement": True,
            "has_cargo_or_vehicle": True,
            "has_freight_terms": True,
            "has_multiple_different_lrs": False,
            "detected_lr_numbers": ["888"],
            "page_lr_entries": [{"page_label": "Page 1", "is_consignment_note": True, "lr_number": "888", "doc_type": "consignment_note"}],
            "document_title": "LR 888",
            "key_value_pairs": [
                {"key": "grno (*)", "value": "LR-888"},
                {"key": "grdt *", "value": "08-10-2026"},
                {"key": "Customer Name *", "value": "UNICHARM INDIA PVT. LTD."},
                {"key": "cngr *", "value": "RAW OCR CONSIGNOR"},
                {"key": "cnge *", "value": "APEX PHARMA"},
                {"key": "Vehicle No *", "value": "MH46BU5544"},
                {"key": "ewaybillno", "value": "181234567890"},
            ],
        })

        class _FakeResp:
            text = fake_ocr_json

        call_counter = {"gemini": 0}

        class _FakeModel:
            def __init__(self, *args, **kwargs):
                pass

            def generate_content(self, *args, **kwargs):
                call_counter["gemini"] += 1
                return _FakeResp()

        async def mock_enrich_fail(data_dict, **_kwargs):
            return dict(data_dict), easywaybill_service.build_enrichment_meta(
                "server_error", ewaybill_no="181234567890"
            )

        async def mock_enrich_success(data_dict, **kwargs):
            out = dict(data_dict)
            manual = set(kwargs.get("manual_fields") or ())
            updated = []
            if "Valid Upto" not in manual:
                out["Valid Upto"] = "12-10-2026"
                updated.append("Valid Upto")
            return out, easywaybill_service.build_enrichment_meta(
                "partial_success" if manual else "success",
                ewaybill_no="181234567890",
                updated_fields=updated,
            )

        with patch.object(main.genai, "GenerativeModel", _FakeModel), \
             patch.object(main.easywaybill_service, "enrich_ocr_result", side_effect=mock_enrich_fail), \
             patch.object(main.audit_snapshot, "save_uploaded_lr_document", return_value=("lr888.jpg", os.path.join(self._tmp_dir.name, "lr888.jpg"))), \
             patch.object(main.file_lifecycle_service, "record_file_creation", return_value={"versions": []}), \
             patch.object(main.user_cloud_service, "record_uploaded_lr", return_value=None):
            upload = UploadFile(BytesIO(img_bytes), filename="sample.jpg", headers=Headers({"content-type": "image/jpeg"}))
            res = asyncio.run(
                main.extract_handwriting(
                    request=_FakeWebRequest(upload=upload, client_source="web"),
                    file=upload,
                    client_source="web",
                )
            )
            self.assertEqual(res.document_title, "LR 888")
            self.assertEqual(call_counter["gemini"], 1)
            # Existing OCR + Web Unicharm rule preserved even when EWB API fails
            self.assertEqual(res.data["Customer Name *"], "Global Marketing")
            self.assertEqual(res.data["cngr *"], "RAW OCR CONSIGNOR")
            self.assertEqual(res.ewaybill_enrichment["status"], "server_error")

        # Unauthenticated /api/ewaybill/lookup returns 401
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(
                main.lookup_ewaybill_details(
                    main.EwayBillLookupRequest(ewaybill_no="181234567890", current_data={}),
                    request=_FakeWebRequest(),
                    authorization=None,
                )
            )
        self.assertEqual(ctx.exception.status_code, 401)

        # Authenticated /api/ewaybill/lookup recomputes Transit Days & respects manual_fields
        with patch.object(main.auth_service, "get_session_user", return_value={"mobile": "9999999999"}), \
             patch.object(main.easywaybill_service, "enrich_ocr_result", side_effect=mock_enrich_success):
            ok_res = asyncio.run(
                main.lookup_ewaybill_details(
                    main.EwayBillLookupRequest(
                        ewaybill_no="181234567890",
                        current_data={"grdt": "08-10-2026"},
                        manual_fields=[],
                        client_source="android",
                    ),
                    request=_FakeWebRequest(),
                    authorization="Bearer valid_tok",
                )
            )
            self.assertTrue(ok_res["success"])
            self.assertEqual(ok_res["data"]["Valid Upto"], "12-10-2026")
            self.assertEqual(ok_res["data"]["Transit Days"], "4")
            self.assertEqual(ok_res["ewaybill_enrichment"]["status"], "success")

    def test_excel_58_column_schema_and_enriched_export_mapping(self):
        self.assertEqual(len(main.LR_FORMAT_49_HEADERS), 58)
        enriched_doc = {
            "grno": "LR-900",
            "grdt": "08-10-2026",
            "Customer Name *": "Global Marketing",
            "cngr *": "ACME LOGISTICS PVT LTD, PLOT 42, MIDC - 410208",
            "cngrgstno *": "27AABCU9603R1ZM",
            "cnge *": "APEX PHARMA DISTRIBUTORS, PEENYA - 560058",
            "cngegstno *": "29AAACB2894G1ZN",
            "Vehicle No *": "MH46BU5544",
            "ewaybillno": "181234567890",
            "ewaybilldt": "08-10-2026",
            "Valid Upto": "12-10-2026",
            "invoiceno": "INV-2026-9988",
            "invoiedt": "08-10-2026",
            "valgoods": "118000.5",
            "ewaybill_enrichment": {"status": "success", "updated_fields": ["cngr *"]},
        }
        row = main.map_to_gr_row(enriched_doc, main.LR_FORMAT_49_HEADERS)
        self.assertEqual(len(row), 58)
        idx = {h: i for i, h in enumerate(main.LR_FORMAT_49_HEADERS)}
        self.assertEqual(row[idx["Consignor"]], enriched_doc["cngr *"])
        self.assertEqual(row[idx["ConsignorGST"]], "27AABCU9603R1ZM")
        self.assertEqual(row[idx["Consignee"]], enriched_doc["cnge *"])
        self.assertEqual(row[idx["ConsigneeGST"]], "29AAACB2894G1ZN")
        self.assertEqual(row[idx["VehicleNo"]], "MH46BU5544")
        self.assertEqual(str(row[idx["EwayBillNo"]]), "181234567890")
        self.assertEqual(row[idx["EwayBillDate"]], "08-10-2026")
        self.assertEqual(row[idx["ValidUpto"]], "12-10-2026")
        self.assertEqual(row[idx["InvoiceNo"]], "INV-2026-9988")
        self.assertEqual(row[idx["InvoieDate"]], "08-10-2026")
        self.assertEqual(float(row[idx["ValueOfGoods"]]), 118000.5)

    def test_web_html_dynamic_highlight_and_syntax(self):
        html_path = os.path.join(CURRENT_DIR, "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()

        for marker in (
            'id="ewaybillStatusBox"',
            'id="ewaybillStatusText"',
            'id="ewaybillHighlightHint"',
            "Green border indicates information updated from E-Way Bill.",
            "ewb-field-highlight:not(.border-red-500)",
            "STEP2_INPUT_CONFIG",
            "fieldKey:",
            "/api/ewaybill/lookup",
        ):
            self.assertIn(marker, html)

        # Refresh buttons are removed per UI requirement
        self.assertNotIn('id="btnRefreshEwaybillWeb"', html)
        self.assertNotIn('id="btnRefreshEwaybillOtherWeb"', html)

        # No separate frontend EWB allowlist and no removed mismatch/review_required statuses
        self.assertNotIn("EWB_FIELD_TO_WEB_ID", html)
        self.assertNotIn("WEB_ID_TO_EWB_KEY", html)
        self.assertNotIn("ewbCanonicalFields", html)
        self.assertNotIn("E-Way Bill details do not match LR", html)
        self.assertNotIn("Manual verification required", html)

        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        js_tmp = os.path.join(self._tmp_dir.name, "web_check.js")
        with open(js_tmp, "w", encoding="utf-8") as wf:
            wf.write("\n".join(scripts))
        chk = subprocess.run(["node", "--check", js_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)


if __name__ == "__main__":
    unittest.main()
