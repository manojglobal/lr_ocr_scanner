import asyncio
import base64
import json
import os
import re
import shutil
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
from auth_test_helpers import test_session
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
            if path.endswith("/ewb/refreshEwb"):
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
        self.assertEqual(r1["data_source"], "live_nic")
        self.assertFalse(r1["fallback_used"])
        # Only 1 initlogin, 1 completelogin, 1 getbusiness across 2 EWB lookups; zero /ewb/data fallback calls
        paths = [c[1].split("/ezewb/v1")[-1] for c in calls]
        self.assertEqual(
            paths,
            ["/auth/initlogin", "/auth/completelogin", "/org/getbusiness", "/ewb/refreshEwb", "/ewb/refreshEwb"],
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
            if path.endswith("/ewb/refreshEwb"):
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
            if path.endswith("/ewb/refreshEwb"):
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
            if path.endswith("/ewb/refreshEwb"):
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
            if path.endswith("/ewb/refreshEwb"):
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
            (httpx.Response(200, json={"status": 0, "message": "Rate limit", "errorList": [{"field": "658"}]}), "rate_limited"),
            (httpx.Response(200, json={"status": 0, "message": "NIC down", "errorList": [{"field": "357"}]}), "nic_error"),
            (httpx.Response(200, json={"status": 0, "message": "Cancelled", "errorList": [{"field": "343"}]}), "cancelled_ewb"),
            (httpx.Response(200, json={"status": 0, "message": "Invalid", "errorList": [{"field": "301"}]}), "invalid_number"),
            (httpx.Response(200, json={"status": 0, "message": "Invalid", "errorList": [{"field": "344"}]}), "invalid_number"),
            (httpx.Response(200, json={"status": 0, "message": "Numeric", "errorList": [{"field": "395"}]}), "invalid_number"),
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
                if p.endswith("/ewb/refreshEwb") or p.endswith("/ewb/data"):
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
        self.assertEqual(enriched["orgrefcode"], "NAVI MUMBAI")
        self.assertEqual(enriched["Origen"], "NAVI MUMBAI")
        self.assertEqual(enriched["destrefcode"], "BENGALURU")
        self.assertEqual(enriched["Destination"], "BENGALURU")
        self.assertEqual(enriched["PickupPoint"], "NAVI MUMBAI")
        self.assertEqual(enriched["DeliveryPoint"], "BENGALURU")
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
        self.assertIn("orgrefcode", meta["updated_fields"])
        self.assertIn("destrefcode", meta["updated_fields"])
        self.assertIn("PickupPoint", meta["updated_fields"])
        self.assertIn("DeliveryPoint", meta["updated_fields"])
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

    def test_missing_or_invalid_ewaybill_numbers_skip_all_http_calls(self):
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

        _, meta_glued = asyncio.run(_run("102564716297142564716299"))
        self.assertEqual(meta_glued["status"], "invalid_number")
        self.assertFalse(called)

        _, meta_short = asyncio.run(_run("1290685346"))
        self.assertEqual(meta_short["status"], "invalid_number")
        self.assertFalse(called)

        _, meta_alpha = asyncio.run(_run("ABC-123"))
        self.assertEqual(meta_alpha["status"], "invalid_number")
        self.assertFalse(called)

    def test_multi_ewb_prompt_normalization_and_idempotence(self):
        self.assertIn("Consolidated E-Way Bill", main.MULTI_DOCUMENT_CONSIGNMENT_RULE)
        self.assertIn("Item Details", main.MULTI_DOCUMENT_CONSIGNMENT_RULE)
        self.assertEqual(
            easywaybill_service.extract_ewaybill_numbers(
                "102564716297, 142564716299, 172564716298, 102564716297, 1290685346"
            ),
            ["102564716297", "142564716299", "172564716298"],
        )
        # Never split glued 24-digit string into guessed 12-digit numbers
        self.assertEqual(
            easywaybill_service.extract_ewaybill_numbers("102564716297142564716299"),
            [],
        )

        raw_doc = {
            "grno": "LR-29356",
            "grdt": "29-09-2026",
            "ewaybillno": "102564716297, 142564716299, 172564716298",
            "Valid Upto": "13-10-2026, 10-12-2026, 13-10-2026",
            "invoiedt": "29-09-2026, 29-09-2026, 29-09-2026",
        }
        once = main.canonicalize_extracted_data(raw_doc)
        twice = main.canonicalize_extracted_data(once)
        self.assertEqual(once["ewaybillno"], "102564716297, 142564716299, 172564716298")
        self.assertEqual(twice["ewaybillno"], "102564716297, 142564716299, 172564716298")
        self.assertEqual(twice["Valid Upto"], "13-10-2026, 10-12-2026, 13-10-2026")
        self.assertEqual(twice["invoiedt"], "29-09-2026, 29-09-2026, 29-09-2026")

    def test_concurrent_multi_ewb_semaphore_limit_and_order_preservation(self):
        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))
        ewb_list = [
            "102564716291",
            "102564716292",
            "102564716293",
            "102564716294",
            "102564716295",
            "102564716296",
        ]
        in_flight = 0
        max_concurrent = 0
        auth_calls = []
        cewb_called = False

        async def async_handler(request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, max_concurrent, cewb_called
            p = request.url.path
            if "/cewb/" in p:
                cewb_called = True
            if p.endswith("/auth/initlogin"):
                auth_calls.append("init")
                return httpx.Response(200, json={"status": 1, "response": {"token": "init-t", "orgs": [{"orgId": "1"}]}})
            if p.endswith("/auth/completelogin"):
                auth_calls.append("complete")
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if p.endswith("/org/getbusiness"):
                auth_calls.append("biz")
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if p.endswith("/ewb/refreshEwb"):
                in_flight += 1
                max_concurrent = max(max_concurrent, in_flight)
                try:
                    ewb_no = request.url.params.get("ewbNo", "")
                    idx = ewb_list.index(ewb_no)
                    # Vary delays so completion finishes out of order
                    await asyncio.sleep(0.03 * (6 - idx))
                    return httpx.Response(
                        200,
                        json={
                            "status": 1,
                            "response": _sample_ewb_response(
                                ewb_no,
                                docNo=f"INV-{idx + 1}",
                                docDate="29-09-2026",
                                validUpto="13/10/2026 11:59:00 PM" if idx % 2 == 0 else "10/12/2026 11:59:00 PM",
                                totalValue=100000.0 + idx,
                                totInvValue=None,
                            ),
                        },
                    )
                finally:
                    in_flight -= 1
            return httpx.Response(404)

        async def _run():
            cfg = _make_config()
            cfg = easywaybill_service.EasyWayBillConfig(
                enabled=cfg.enabled,
                base_url=cfg.base_url,
                userid=cfg.userid,
                password=cfg.password,
                timeout_seconds=cfg.timeout_seconds,
                refresh_margin_seconds=cfg.refresh_margin_seconds,
                auth_cooldown_seconds=cfg.auth_cooldown_seconds,
                max_auth_failures_before_cooldown=cfg.max_auth_failures_before_cooldown,
                org_id_hint=cfg.org_id_hint,
                gstin_hint=cfg.gstin_hint,
                max_concurrent_requests=3,
            )
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(async_handler)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    {"grno": "LR-6", "grdt": "29-09-2026", "ewaybillno": ", ".join(ewb_list)},
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )

        enriched, meta = asyncio.run(_run())
        self.assertFalse(cewb_called)
        self.assertEqual(len(auth_calls), 3)  # single login for all 6 EWBs
        self.assertLessEqual(max_concurrent, 3)
        self.assertGreaterEqual(max_concurrent, 2)
        self.assertEqual(meta["status"], "success")
        self.assertEqual([it["ewaybill_no"] for it in meta["ewaybill_items"]], ewb_list)
        self.assertEqual([it["invoice_no"] for it in meta["ewaybill_items"]], [f"INV-{i}" for i in range(1, 7)])
        self.assertEqual(
            enriched["invoiceno"],
            "INV-1, INV-2, INV-3, INV-4, INV-5, INV-6",
        )
        self.assertEqual(
            enriched["Valid Upto"],
            "13-10-2026, 10-12-2026, 13-10-2026, 10-12-2026, 13-10-2026, 10-12-2026",
        )

    def test_multi_ewb_partial_failure_isolation_and_decimal_valgoods_guard(self):
        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))

        def handler(request: httpx.Request) -> httpx.Response:
            p = request.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "init-t", "orgs": [{"orgId": "1"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            ewb_no = request.url.params.get("ewbNo", "")
            if ewb_no == "102564716297":
                return httpx.Response(
                    200,
                    json={
                        "status": 1,
                        "response": _sample_ewb_response(
                            ewb_no, docNo="15037I26-001007", docDate="29-09-2026",
                            validUpto="13/10/2026 11:59:00 PM", totalValue=651591.0, totInvValue=None,
                        ),
                    },
                )
            if ewb_no == "142564716299":
                return httpx.Response(
                    200,
                    json={
                        "status": 1,
                        "response": _sample_ewb_response(
                            ewb_no, docNo="15037I26-001006", docDate="29-09-2026",
                            validUpto="10/12/2026 11:59:00 PM", totalValue=261274.0, totInvValue=None,
                        ),
                    },
                )
            if ewb_no == "172564716298":
                return httpx.Response(200, json={"status": 0, "errorList": [{"field": "604"}], "message": "No record found"})
            return httpx.Response(404)

        async def _run_partial():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    {
                        "grno": "LR-PARTIAL",
                        "grdt": "29-09-2026",
                        "valgoods": "1255714",
                        "ewaybillno": "102564716297, 142564716299, 172564716298",
                    },
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )

        enriched, meta = asyncio.run(_run_partial())
        self.assertEqual(meta["status"], "partial_success")
        # 2 succeeded, 1 failed -> complete OCR valgoods MUST be preserved rather than replaced by partial sum
        self.assertEqual(enriched["valgoods"], "1255714")
        self.assertEqual(len(meta["ewaybill_items"]), 3)
        self.assertEqual(meta["ewaybill_items"][0]["status"], "success")
        self.assertEqual(meta["ewaybill_items"][1]["status"], "success")
        self.assertEqual(meta["ewaybill_items"][2]["status"], "not_found")
        self.assertEqual(enriched["Valid Upto"], "13-10-2026, 10-12-2026")
        self.assertEqual(enriched["invoiedt"], "29-09-2026, 29-09-2026")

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
        self.assertIn("[EasyWayBill] Starting lookup for 1 E-Way Bill(s): 181234567890", out)
        self.assertIn("Calling API 1: POST", out)
        self.assertIn("Calling API 4: GET", out)
        self.assertNotIn(secret_pwd, out)
        self.assertNotIn("INIT_SECRET_TOK", out)
        self.assertNotIn(final_jwt, out)

    # ------------------------------------------------------------------
    # 3. FastAPI Endpoints, Excel Schema & Web Frontend Contract
    # ------------------------------------------------------------------
    def test_extract_handwriting_and_lookup_endpoint(self):
        auth = self.enterContext(test_session())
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
                    authorization=auth, request=_FakeWebRequest(upload=upload, client_source="web"),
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

    def test_excel_workbook_multi_ewb_comma_separated_and_single_date_preservation(self):
        from openpyxl import load_workbook

        single_doc = {
            "grno": "LR-SINGLE",
            "grdt": "29-09-2026",
            "Customer Name *": "Global Marketing",
            "cngr *": "Unicharm India Pvt Ltd.",
            "cnge *": "GLOBAL MARKETING-PUNJAB TT",
            "Vehicle No *": "RJ32GE4379",
            "freight  *": "2200",
            "ewaybillno": "102564716297",
            "ewaybilldt": "29-09-2026",
            "Valid Upto": "13-10-2026",
            "invoiceno": "15037I26-001007",
            "invoiedt": "29-09-2026",
            "valgoods": "651591",
        }
        multi_doc = {
            "grno": "LR-MULTI",
            "grdt": "29-09-2026",
            "Customer Name *": "Global Marketing",
            "cngr *": "Unicharm India Pvt Ltd.",
            "cnge *": "GLOBAL MARKETING-PUNJAB TT",
            "Vehicle No *": "RJ32GE4379",
            "freight  *": "2200",
            "ewaybillno": "102564716297, 142564716299, 172564716298",
            "ewaybilldt": "29-09-2026",
            "Valid Upto": "13-10-2026, 10-12-2026, 13-10-2026",
            "invoiceno": "15037I26-001007, 15037I26-001006, 15037I26-001008",
            "invoiedt": "29-09-2026, 29-09-2026, 29-09-2026",
            "valgoods": "651591, 261274, 342849",
            "ftl": "FTL",
        }

        wb, file_bytes, _, _ = main._build_workbook_for_docs(
            [
                main.SingleDocumentExport(filename="single.pdf", document_title="Single", data=single_doc),
                main.SingleDocumentExport(filename="multi.pdf", document_title="Multi", data=multi_doc),
            ],
            format_type="gr_bnf_58",
            include_audit_meta=False,
        )
        read_wb = load_workbook(BytesIO(file_bytes))
        ws = read_wb.active
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        self.assertEqual(len(headers), 58)
        self.assertEqual(ws.max_row, 3)

        col_idx = {h: i + 1 for i, h in enumerate(headers)}
        # Single row preserves Excel datetime cell for single dates
        single_vu = ws.cell(row=2, column=col_idx["ValidUpto"]).value
        single_id = ws.cell(row=2, column=col_idx["InvoieDate"]).value
        self.assertIsInstance(single_vu, datetime)
        self.assertIsInstance(single_id, datetime)

        # Multi row exports comma-separated strings preserving order & repeated dates
        self.assertEqual(
            ws.cell(row=3, column=col_idx["EwayBillNo"]).value,
            "102564716297, 142564716299, 172564716298",
        )
        self.assertEqual(
            ws.cell(row=3, column=col_idx["InvoiceNo"]).value,
            "15037I26-001007, 15037I26-001006, 15037I26-001008",
        )
        self.assertEqual(
            ws.cell(row=3, column=col_idx["ValidUpto"]).value,
            "13-10-2026, 10-12-2026, 13-10-2026",
        )
        self.assertEqual(
            ws.cell(row=3, column=col_idx["InvoieDate"]).value,
            "29-09-2026, 29-09-2026, 29-09-2026",
        )
        self.assertEqual(float(ws.cell(row=2, column=col_idx["ValueOfGoods"]).value), 651591.0)
        self.assertEqual(
            ws.cell(row=3, column=col_idx["ValueOfGoods"]).value,
            "651591, 261274, 342849",
        )
        # Thousands-grouped single value vs comma-separated multi-row values in canonicalize_extracted_data
        self.assertEqual(main._format_valgoods_or_list("12,55,714.00"), "1255714.00")
        self.assertEqual(main._format_valgoods_or_list("651591, 261274, 342849"), "651591, 261274, 342849")
        # Actual .xlsx keeps header FTL and outputs F in cells below FTL (without changing internal data or ProductName)
        self.assertEqual(headers[col_idx["FTL"] - 1], "FTL")
        self.assertEqual(ws.cell(row=2, column=col_idx["FTL"]).value, "N")
        self.assertEqual(ws.cell(row=3, column=col_idx["FTL"]).value, "F")
        self.assertEqual(ws.cell(row=3, column=col_idx["ProductName"]).value, "Surface-FTL")
        self.assertEqual(main.canonicalize_extracted_data({"ftl": "FTL"})["ftl"], "FTL")

    def test_web_html_dynamic_highlight_and_syntax(self):
        html_path = os.path.join(CURRENT_DIR, "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()

        for marker in (
            'id="ewaybillStatusBox"',
            'id="ewaybillStatusText"',
            'id="ewaybillHighlightHint"',
            'id="ewbDetailsCardWeb"',
            "Green border indicates information updated from E-Way Bill.",
            "ewb-field-highlight:not(.border-red-500)",
            "STEP2_INPUT_CONFIG",
            "fieldKey:",
            "/api/ewaybill/lookup",
            "onEwbRowDatePickerChangeWeb",
            "openHybridDatePickerWeb",
            "ewb-clay-blocked",
            "EWB_MAX_RETRY_ATTEMPTS_WEB = 3",
            "ewb-spin",
            "splitValgoodsListWeb",
        ):
            self.assertIn(marker, html)

        # Refresh, +Add, row-delete buttons, and removed EWB table summary footer are absent per UI requirement
        self.assertNotIn('id="btnRefreshEwaybillWeb"', html)
        self.assertNotIn('id="btnRefreshEwaybillOtherWeb"', html)
        self.assertNotIn('id="btnAddEwbRowWeb"', html)
        self.assertNotIn("addEwbItemRowWeb", html)
        self.assertNotIn("removeEwbItemRowWeb", html)
        self.assertNotIn('id="ewbTableSummaryWeb"', html)
        self.assertNotIn("records populated from API", html)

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

        # Runtime check in Node VM: 3-try Retry/Fetch block + no error loops + separated valgoods
        ewb_start = html.index("const EWB_STATUS_META_WEB =")
        fetch_start = html.index("async function fetchSingleEwbRowWeb", ewb_start)
        body_start = html.index("{", fetch_start)
        depth = 0
        fetch_end = body_start
        for i in range(body_start, len(html)):
            if html[i] == "{":
                depth += 1
            elif html[i] == "}":
                depth -= 1
                if depth == 0:
                    fetch_end = i + 1
                    break
        slice_js = html[ewb_start:fetch_end]
        vm_runner = os.path.join(self._tmp_dir.name, "web_ewb_vm_test.js")
        with open(vm_runner, "w", encoding="utf-8") as rf:
            rf.write(
                """
const assert = require('assert');
const vm = require('vm');
let fetchCalls = 0;
let rendered = [];
const ctx = {
  console, setTimeout, clearTimeout,
  window: {},
  navigator: { onLine: true },
  document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] },
  requestAnimationFrame: (cb) => setTimeout(cb, 0),
  escapeHtmlStr: (s) => String(s ?? ''),
  normalizeFieldTokenWeb: (s) => String(s ?? '').trim().toLowerCase(),
  formatDdMmYyyyWeb: (s) => String(s ?? ''),
  formatEwbValidUptoWeb: (s) => String(s ?? ''),
  sanitizeEwbValidUptoWeb: (s) => String(s ?? ''),
  renderEwaybillStatusWeb: () => {},
  syncEwbStateAndSaveDebouncedWeb: () => {},
  setFieldValueAndRefresh: () => {},
  updateModalUiFromItem: () => {},
  showToast: () => {},
  currentUser: null,
  verifiedBatch: [],
  currentEditTab: 'other',
  populateEditForm: () => {},
  switchTab: () => {},
  syncEditFormToActiveItem: () => {
    ctx.activeItem.ewaybill_enrichment.ewaybill_items =
      ctx.activeItem.ewaybill_enrichment.ewaybill_items.map((r) => ({ ...r }));
  },
  applyEwbLookupMetadataWeb: () => {},
  saveUserBatches: () => {},
  saveCurrentBatch: async () => {},
  authFetch: async (...args) => ctx.fetch(...args),
  fetch: async () => {
    fetchCalls += 1;
    return {
      ok: true,
      status: 200,
      json: async () => ({
        status: 1,
        data: {},
        ewaybill_enrichment: {
          status: 'not_found',
          ewaybill_items: [{ ewb_no: '731674153876', status: 'not_found', message: 'E-Way Bill not found' }]
        }
      })
    };
  },
  activeItem: {
    id: 'item-1',
    data: { ewaybillno: '731674153876' },
    ewaybill_enrichment: {
      ewaybill_items: [{ ewb_no: '731674153876', status: 'not_found', message: 'E-Way Bill not found' }]
    }
  }
};
ctx.verifiedBatch = [ctx.activeItem];
vm.createContext(ctx);
vm.runInContext(
  """
                + repr(slice_js)
                + """ + "\\nthis._fetch = fetchSingleEwbRowWeb; this._renderStatus = renderEwbRowStatusInnerHtmlWeb; this._mode = getEwbRowActionModeWeb; this._calcVal = computeItemsTotalValgoodsWeb; this._onInput = onEwbRowFieldInputWeb;",
  ctx
);
ctx.renderEwbItemsTableWeb = () => {
  const r = ctx.activeItem.ewaybill_enrichment.ewaybill_items[0];
  rendered.push(ctx._renderStatus(r, 0, false));
};
(async () => {
  assert.strictEqual(
    ctx._calcVal([
      { ewaybill_no: '102564716297', invoice_value: '651591' },
      { ewaybill_no: '142564716299', invoice_value: '261274' },
      { ewaybill_no: '172564716298', invoice_value: '342849' }
    ]),
    '651591, 261274, 342849'
  );
  await ctx._fetch(0);
  assert.strictEqual(fetchCalls, 1);
  assert.strictEqual(ctx._mode(ctx.activeItem.ewaybill_enrichment.ewaybill_items[0], false), 'retry');
  await ctx._fetch(0);
  assert.strictEqual(fetchCalls, 2);
  await ctx._fetch(0);
  assert.strictEqual(fetchCalls, 3);
  assert.strictEqual(ctx._mode(ctx.activeItem.ewaybill_enrichment.ewaybill_items[0], false), 'blocked');
  assert.ok(rendered[rendered.length - 1].includes('data-ewb-action="blocked"'));
  assert.ok(rendered[rendered.length - 1].includes('Blocked after 3 tries'));
  // 4th attempt must be blocked without making any network call
  await ctx._fetch(0);
  assert.strictEqual(fetchCalls, 3);
  // Editing back to the same blocked EWB keeps Fetch blocked too
  ctx.isPopulatingEditFormWeb = false;
  ctx._onInput(0, 'ewaybill_no', { value: '731674153876', classList: { add: () => {}, remove: () => {} } });
  assert.strictEqual(ctx._mode(ctx.activeItem.ewaybill_enrichment.ewaybill_items[0], false), 'blocked');
  await ctx._fetch(0);
  assert.strictEqual(fetchCalls, 3);
  // Changing to a new EWB unlocks Fetch cleanly
  ctx._onInput(0, 'ewaybill_no', { value: '142564716299', classList: { add: () => {}, remove: () => {} } });
  assert.strictEqual(ctx._mode(ctx.activeItem.ewaybill_enrichment.ewaybill_items[0], false), 'fetch');
})().catch((e) => { console.error(e); process.exit(1); });
"""
            )
        vm_chk = subprocess.run(["node", vm_runner], capture_output=True, text=True)
        self.assertEqual(vm_chk.returncode, 0, vm_chk.stderr + vm_chk.stdout)

    def test_primary_and_conditional_fallback_matrix(self):
        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))

        # 1) Primary /ewb/refreshEwb succeeds -> zero /ewb/data calls
        called_paths_1 = []

        def h_primary_ok(req: httpx.Request) -> httpx.Response:
            called_paths_1.append(req.url.path)
            if req.url.path.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if req.url.path.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if req.url.path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if req.url.path.endswith("/ewb/refreshEwb"):
                return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response("142564716299")})
            return httpx.Response(404)

        async def _run_1():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_primary_ok)) as c:
                return await easywaybill_service.fetch_ewaybill_details("142564716299", config=cfg, session_manager=mgr, client=c)

        r_ok = asyncio.run(_run_1())
        self.assertTrue(r_ok["ok"])
        self.assertEqual(r_ok["data_source"], "live_nic")
        self.assertFalse(r_ok["fallback_used"])
        self.assertFalse(any(p.endswith("/ewb/data") for p in called_paths_1))

        # 2) Primary returns NIC error 357 -> fallback /ewb/data executes once -> cached_db
        called_paths_2 = []

        def h_fallback_ok(req: httpx.Request) -> httpx.Response:
            called_paths_2.append(req.url.path)
            if req.url.path.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if req.url.path.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if req.url.path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if req.url.path.endswith("/ewb/refreshEwb"):
                return httpx.Response(200, json={"status": 0, "errorList": [{"field": "357"}], "message": "Could not retrieve eway bill details"})
            if req.url.path.endswith("/ewb/data"):
                return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response("142564716299")})
            return httpx.Response(404)

        async def _run_2():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_fallback_ok)) as c:
                return await easywaybill_service.fetch_ewaybill_details("142564716299", config=cfg, session_manager=mgr, client=c)

        r_fb = asyncio.run(_run_2())
        self.assertTrue(r_fb["ok"])
        self.assertEqual(r_fb["data_source"], "cached_db")
        self.assertTrue(r_fb["fallback_used"])
        self.assertEqual(sum(1 for p in called_paths_2 if p.endswith("/ewb/refreshEwb")), 1)
        self.assertEqual(sum(1 for p in called_paths_2 if p.endswith("/ewb/data")), 1)

        # 3) Non-fallback failures (343 cancelled, 429 Retry-After, 301 invalid, 238 auth) NEVER call /ewb/data
        for resp_obj, expected_st in [
            (httpx.Response(200, json={"status": 0, "errorList": [{"field": "343"}], "message": "This e-way bill is cancelled"}), "cancelled_ewb"),
            (httpx.Response(429, headers={"Retry-After": "45"}, json={"status": 0, "message": "Too many requests"}), "rate_limited"),
            (httpx.Response(200, json={"status": 0, "errorList": [{"field": "301"}], "message": "Invalid eway bill number"}), "invalid_number"),
        ]:
            paths_no_fb = []

            def h_no_fb(req: httpx.Request, target_resp=resp_obj) -> httpx.Response:
                paths_no_fb.append(req.url.path)
                if req.url.path.endswith("/auth/initlogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
                if req.url.path.endswith("/auth/completelogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
                if req.url.path.endswith("/org/getbusiness"):
                    return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
                if req.url.path.endswith("/ewb/refreshEwb"):
                    return target_resp
                return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response("142564716299")})

            async def _run_no_fb():
                cfg = _make_config()
                mgr = self._new_mgr()
                async with httpx.AsyncClient(transport=httpx.MockTransport(h_no_fb)) as c:
                    return await easywaybill_service.fetch_ewaybill_details("142564716299", config=cfg, session_manager=mgr, client=c)

            res_no_fb = asyncio.run(_run_no_fb())
            self.assertFalse(res_no_fb["ok"])
            self.assertEqual(res_no_fb["status"], expected_st)
            self.assertFalse(any(p.endswith("/ewb/data") for p in paths_no_fb))
            if expected_st == "rate_limited":
                self.assertEqual(res_no_fb["retry_after_seconds"], 45)

        # 4) Token error 238 renews once and retries primary /ewb/refreshEwb
        jwt_renewed = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        ewb_238_attempts = 0

        def h_238(req: httpx.Request) -> httpx.Response:
            nonlocal ewb_238_attempts
            if req.url.path.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if req.url.path.endswith("/auth/completelogin"):
                tok = final_jwt if ewb_238_attempts == 0 else jwt_renewed
                return httpx.Response(200, json={"status": 1, "response": {"token": tok}})
            if req.url.path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if req.url.path.endswith("/ewb/refreshEwb"):
                ewb_238_attempts += 1
                if ewb_238_attempts == 1:
                    return httpx.Response(200, json={"status": 0, "errorList": [{"field": "238"}], "message": "Invalid auth token"})
                return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response("142564716299")})
            return httpx.Response(404)

        async def _run_238():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_238)) as c:
                return await easywaybill_service.fetch_ewaybill_details("142564716299", config=cfg, session_manager=mgr, client=c)

        res_238 = asyncio.run(_run_238())
        self.assertTrue(res_238["ok"])
        self.assertEqual(ewb_238_attempts, 2)

    def test_ocr_preservation_verification_and_expired_cancelled_status(self):
        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))

        def h_scenarios(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if req.url.path.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if req.url.path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if req.url.path.endswith("/ewb/refreshEwb"):
                ewb_no = req.url.params.get("ewbNo", "")
                if ewb_no == "111111111111":
                    # Expired + shipToTradeName + ewayBillDate fallback
                    resp = _sample_ewb_response(ewb_no, docNo="INV-101", docDate="29-09-2026", validUpto="29/09/2026 11:59:00 PM", totInvValue=5000.0)
                    resp.pop("ewbDate", None)
                    resp["ewayBillDate"] = "28/09/2026 10:00:00 AM"
                    resp["toTrdName"] = ""
                    resp["shipToTradeName"] = "SHIP TO PARTY PVT LTD"
                    return httpx.Response(200, json={"status": 1, "response": resp})
                if ewb_no == "222222222222":
                    # Cancelled doc (status="CANCEL"), should still preserve API fields and show warning without calling /ewb/data
                    resp = _sample_ewb_response(ewb_no, docNo="", docDate="01-10-2026", validUpto="20/12/2099 11:59:00 PM", totInvValue=7500.0)
                    resp["status"] = "CANCEL"
                    return httpx.Response(200, json={"status": 1, "response": resp})
                if ewb_no in ("333333333333", "444444444444"):
                    return httpx.Response(200, json={"status": 0, "errorList": [{"field": "357"}], "message": "Could not retrieve eway bill details"})
            if req.url.path.endswith("/ewb/data"):
                return httpx.Response(200, json={"status": 0, "message": "No data found"})
            return httpx.Response(404)

        # Case A: Both APIs fail for 2 EWBs -> preserve aligned OCR invoice rows, NEVER copy combined valgoods to rows
        async def _run_fail_preserve():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_scenarios)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    {
                        "ewaybillno": "333333333333, 444444444444",
                        "invoiceno": "OCR-INV-1, OCR-INV-2",
                        "invoiedt": "27-09-2026, 28-09-2026",
                        "Valid Upto": "29-09-2026, 30-09-2026",
                        "valgoods": "2100451.00",
                    },
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                )

        enr_fail, meta_fail = asyncio.run(_run_fail_preserve())
        self.assertEqual(enr_fail["valgoods"], "2100451.00")
        self.assertEqual(enr_fail["invoiceno"], "OCR-INV-1, OCR-INV-2")
        self.assertEqual(meta_fail["status"], "server_error")
        self.assertEqual(meta_fail["ewaybill_items"][0]["invoice_no"], "OCR-INV-1")
        self.assertEqual(meta_fail["ewaybill_items"][1]["invoice_no"], "OCR-INV-2")
        self.assertEqual(meta_fail["ewaybill_items"][0]["invoice_date"], "27-09-2026")
        self.assertEqual(meta_fail["ewaybill_items"][0]["invoice_value"], "")
        self.assertEqual(meta_fail["ewaybill_items"][1]["invoice_value"], "")
        self.assertEqual(meta_fail["ewaybill_items"][0]["updated_fields"], [])

        # Case B: Expired single EWB + shipToTradeName + ewayBillDate + Invoice verification (match vs mismatch)
        async def _run_expired():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_scenarios)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    {
                        "ewaybillno": "111111111111",
                        "invoiceno": "INV-101",
                        "invoiedt": "29-09-2026",
                        "valgoods": "4900",
                    },
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                )

        enr_exp, meta_exp = asyncio.run(_run_expired())
        self.assertEqual(enr_exp["cnge *"], "SHIP TO PARTY PVT LTD")
        self.assertEqual(enr_exp["ewaybilldt"], "28-09-2026")
        self.assertEqual(enr_exp["valgoods"], "5000")
        row0 = meta_exp["ewaybill_items"][0]
        self.assertTrue(row0["is_expired"])
        self.assertEqual(row0["message"], "This E-Way Bill has expired.")
        self.assertEqual(row0["verification"]["invoice_no"], "verified")
        self.assertEqual(row0["verification"]["invoice_date"], "verified")
        self.assertEqual(row0["verification"]["invoice_value"], "mismatch_updated")
        self.assertEqual(row0["ocr_field_values"]["invoice_value"], "4900")
        self.assertIn("This E-Way Bill has expired.", meta_exp["message"])

        # Case C: Cancelled EWB (status="CANCEL") preserves OCR missing docNo (ocr_preserved) without green border on invoice_no
        async def _run_cancelled():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_scenarios)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    {
                        "ewaybillno": "222222222222",
                        "invoiceno": "OCR-KEEP-ME",
                        "invoiedt": "",
                        "valgoods": "",
                    },
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                )

        enr_can, meta_can = asyncio.run(_run_cancelled())
        row_can = meta_can["ewaybill_items"][0]
        self.assertTrue(row_can["is_cancelled"])
        self.assertEqual(row_can["message"], "This E-Way Bill is cancelled.")
        self.assertEqual(row_can["invoice_no"], "OCR-KEEP-ME")
        self.assertNotIn("invoice_no", row_can["updated_fields"])
        self.assertNotIn("invoiceno", meta_can["updated_fields"])
        self.assertEqual(enr_can["invoiceno"], "OCR-KEEP-ME")
        self.assertEqual(row_can["verification"]["invoice_no"], "ocr_preserved")
        self.assertEqual(row_can["verification"]["invoice_date"], "auto_filled")
        self.assertEqual(row_can["verification"]["invoice_value"], "auto_filled")
        self.assertIn("This E-Way Bill is cancelled.", meta_can["message"])

        # Case D: Uncertain multi-EWB OCR invoice association -> verification_unavailable
        async def _run_uncertain():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_scenarios)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    {
                        "ewaybillno": "111111111111, 222222222222",
                        "invoiceno": "ONLY-ONE-INV",
                        "invoiedt": "29-09-2026",
                        "valgoods": "12500",
                    },
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                )

        _, meta_unc = asyncio.run(_run_uncertain())
        self.assertEqual(meta_unc["ewaybill_items"][0]["verification"]["invoice_no"], "verification_unavailable")
        self.assertEqual(meta_unc["ewaybill_items"][0]["verification"]["invoice_date"], "verification_unavailable")
        self.assertEqual(meta_unc["ewaybill_items"][0]["verification"]["invoice_value"], "verification_unavailable")

    def test_configurable_concurrency_6_and_semaphore_release_on_failure(self):
        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))
        ewb_list = [f"10256471629{i}" for i in range(1, 7)]
        in_flight = 0
        max_seen = 0

        async def h_six(req: httpx.Request) -> httpx.Response:
            nonlocal in_flight, max_seen
            p = req.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if p.endswith("/ewb/refreshEwb"):
                in_flight += 1
                max_seen = max(max_seen, in_flight)
                try:
                    await asyncio.sleep(0.03)
                    ewb_no = req.url.params.get("ewbNo", "")
                    if ewb_no.endswith("3"):
                        return httpx.Response(500, text="err")
                    return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response(ewb_no)})
                finally:
                    in_flight -= 1
            if p.endswith("/ewb/data"):
                in_flight += 1
                max_seen = max(max_seen, in_flight)
                try:
                    return httpx.Response(500, text="fb-err")
                finally:
                    in_flight -= 1
            return httpx.Response(404)

        async def _run():
            cfg = easywaybill_service.EasyWayBillConfig(
                enabled=True,
                base_url="https://api.easywaybill.in/ezewb/v1",
                userid="u",
                password="p",
                timeout_seconds=5.0,
                refresh_margin_seconds=300,
                auth_cooldown_seconds=30,
                max_concurrent_requests=6,
            )
            mgr = self._new_mgr()
            sem = asyncio.Semaphore(6)
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_six)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    {"ewaybillno": ", ".join(ewb_list)},
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                    semaphore=sem,
                ), sem

        (enriched, meta), sem = asyncio.run(_run())
        self.assertEqual(max_seen, 6)
        self.assertEqual(sem._value, 6)
        self.assertEqual(easywaybill_service.load_ewaybill_config().max_concurrent_requests, 12)
        self.assertEqual([it["ewaybill_no"] for it in meta["ewaybill_items"]], ewb_list)
        self.assertEqual(meta["status"], "partial_success")

    def test_round_robin_12_concurrent_semaphore_fair_across_users(self):
        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))
        user_a_ewbs = [f"1025647161{i:02d}" for i in range(1, 21)]  # 20 EWBs for User A
        user_b_ewbs = [f"2025647162{i:02d}" for i in range(1, 4)]   # 3 EWBs for User B
        in_flight = 0
        max_seen = 0
        refresh_count = 0
        data_count = 0
        start_order: list[str] = []

        async def h_fair(req: httpx.Request) -> httpx.Response:
            nonlocal in_flight, max_seen, refresh_count, data_count
            p = req.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if p.endswith("/ewb/refreshEwb"):
                refresh_count += 1
                ewb_no = req.url.params.get("ewbNo", "")
                start_order.append("A" if ewb_no.startswith("1") else "B")
                in_flight += 1
                max_seen = max(max_seen, in_flight)
                try:
                    await asyncio.sleep(0.03)
                    return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response(ewb_no)})
                finally:
                    in_flight -= 1
            if p.endswith("/ewb/data"):
                data_count += 1
            return httpx.Response(404)

        async def _run_fair():
            cfg = easywaybill_service.EasyWayBillConfig(
                enabled=True,
                base_url="https://api.easywaybill.in/ezewb/v1",
                userid="u",
                password="p",
                timeout_seconds=5.0,
                refresh_margin_seconds=300,
                auth_cooldown_seconds=30,
            )
            self.assertEqual(cfg.max_concurrent_requests, 12)
            sem = easywaybill_service.get_ewb_request_semaphore()
            self.assertEqual(sem._value, 12)
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_fair)) as c:
                # Warm session cache so both users launch EWB fetches immediately
                await mgr.get_valid_session(cfg, client=c)
                t_a = asyncio.create_task(
                    easywaybill_service.enrich_ocr_result(
                        {"ewaybillno": ", ".join(user_a_ewbs)},
                        config=cfg,
                        session_manager=mgr,
                        client=c,
                        semaphore=sem,
                        round_robin_key="user_A",
                    )
                )
                await asyncio.sleep(0.005)  # Let User A saturate all 12 slots and queue 8 more
                t_b = asyncio.create_task(
                    easywaybill_service.enrich_ocr_result(
                        {"ewaybillno": ", ".join(user_b_ewbs)},
                        config=cfg,
                        session_manager=mgr,
                        client=c,
                        semaphore=sem,
                        round_robin_key="user_B",
                    )
                )
                res_a, res_b = await asyncio.gather(t_a, t_b)
                return res_a, res_b, sem

        (_, meta_a), (_, meta_b), sem = asyncio.run(_run_fair())
        self.assertEqual(max_seen, 12)
        self.assertEqual(sem._value, 12)
        self.assertEqual(refresh_count, 23)
        self.assertEqual(data_count, 0)  # /ewb/data is NEVER used as primary!
        self.assertEqual(meta_a["status"], "success")
        self.assertEqual(meta_b["status"], "success")
        # User B's 3 EWBs interleaved via round-robin BEFORE User A's last EWBs (not stuck at indices 20,21,22)
        last_b_idx = max(idx for idx, who in enumerate(start_order) if who == "B")
        self.assertLess(last_b_idx, 20, f"Expected User B to interleave before User A finished, got {start_order}")

    def test_type3_lr_bilty_ewaybill_prompts_extraction_and_manual_fallback(self):
        # All prompts include/pair with Type 3 rules without conflicting "page-only" text
        self.assertIn("Type 3", main.MULTI_DOCUMENT_CONSIGNMENT_RULE)
        self.assertIn("NO-GUESSING RULE", main.MULTI_DOCUMENT_CONSIGNMENT_RULE)
        self.assertIn("stamps", main.MULTI_DOCUMENT_CONSIGNMENT_RULE)
        for prompt_text in (
            main.DEFAULT_HANDWRITTEN_OCR_PROMPT,
            main.DEFAULT_UNICHARM_OCR_PROMPT,
            main.DEFAULT_PATANJALI_OCR_PROMPT,
            main.DEFAULT_HIMALAYA_OCR_PROMPT,
            main.DEFAULT_GOLD_PLUS_OCR_PROMPT,
        ):
            self.assertTrue(
                ("bilty" in prompt_text.lower()) or ("lr" in prompt_text.lower()),
                "Prompt must allow E-Way Bill extraction from LR/Bilty",
            )
        self.assertNotIn("from E-Way Bill page(s) (single", main.DEFAULT_UNICHARM_OCR_PROMPT)
        self.assertNotIn("printed under 'Eway Bill No' (single", main.DEFAULT_PATANJALI_OCR_PROMPT)

        # Handwritten/incomplete/stamp-obscured (like 33119.pdf: 21228044 + obscured last 4 digits)
        self.assertEqual(easywaybill_service.extract_ewaybill_numbers("21228044"), [])
        self.assertEqual(easywaybill_service.extract_ewaybill_numbers("21228044XXXX"), [])
        self.assertEqual(easywaybill_service.extract_ewaybill_numbers("E-way Bill No. 21228044"), [])
        canon_incomplete = main.canonicalize_extracted_data({
            "grno": "33119",
            "grdt": "04-09-2026",
            "Customer Name *": "HIMALAYA WELLNESS COMPANY",
            "invoiceno": "SM 2627/0811",
            "invoiedt": "04-09-2026",
            "valgoods": "1577070.00",
            "ewaybillno": "21228044XXXX",
        })
        self.assertEqual(canon_incomplete["ewaybillno"], "")
        self.assertEqual(canon_incomplete["invoiceno"], "SM 2627/0811")
        self.assertEqual(canon_incomplete["valgoods"], "1577070.00")

        # Prefixed/handwritten/printed on LR, multiple separators, and LR+page duplicates
        self.assertEqual(
            easywaybill_service.extract_ewaybill_numbers("E-way Bill No. 102564021724"),
            ["102564021724"],
        )
        self.assertEqual(
            easywaybill_service.extract_ewaybill_numbers("1025 6402 1724"),
            ["102564021724"],
        )
        self.assertEqual(
            easywaybill_service.extract_ewaybill_numbers("102564716297 / 142564716299, 102564716297"),
            ["102564716297", "142564716299"],
        )

        # LR with no separate EWB page triggers /ewb/refreshEwb -> fallback /ewb/data cleanly
        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))
        paths_seen = []

        def h_lr_only(req: httpx.Request) -> httpx.Response:
            paths_seen.append(req.url.path)
            if req.url.path.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if req.url.path.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if req.url.path.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if req.url.path.endswith("/ewb/refreshEwb"):
                return httpx.Response(200, json={"status": 1, "response": _sample_ewb_response(req.url.params["ewbNo"])})
            return httpx.Response(404)

        async def _run_lr_only():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_lr_only)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    main.canonicalize_extracted_data({
                        "grno": "LR-ONLY",
                        "grdt": "29-09-2026",
                        "ewaybillno": "EWB No: 102564021724, 102564021724",
                    }),
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                )

        enr_lr, meta_lr = asyncio.run(_run_lr_only())
        self.assertEqual(meta_lr["status"], "success")
        self.assertEqual(enr_lr["ewaybillno"], "102564021724")
        self.assertEqual(len(meta_lr["ewaybill_items"]), 1)
        self.assertEqual(sum(1 for p in paths_seen if p.endswith("/ewb/refreshEwb")), 1)
        self.assertFalse(any(p.endswith("/ewb/data") for p in paths_seen))

    def test_type4_invoice_details_table_and_all_four_cases(self):
        # All 4 E-Way Bill extraction cases must coexist without contradiction in common & customer prompts
        for marker in ("Type 1", "Type 2", "Type 3", "Type 4", "INVOICE DETAILS", "total / summary row"):
            self.assertIn(marker, main.MULTI_DOCUMENT_CONSIGNMENT_RULE)
        for prompt_text in (
            main.DEFAULT_HANDWRITTEN_OCR_PROMPT,
            main.DEFAULT_PATANJALI_OCR_PROMPT,
            main.DEFAULT_UNICHARM_OCR_PROMPT,
            main.DEFAULT_HIMALAYA_OCR_PROMPT,
            main.DEFAULT_GOLD_PLUS_OCR_PROMPT,
        ):
            self.assertIn("Type 1/2/3/4", prompt_text)

        final_jwt = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=4))

        def h_tbl(req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "1"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": final_jwt}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAICB1234F1Z2"}]})
            if p.endswith("/ewb/refreshEwb"):
                ewb_no = req.url.params.get("ewbNo", "")
                if ewb_no == "851750165914":
                    return httpx.Response(
                        200,
                        json={
                            "status": 1,
                            "response": _sample_ewb_response(
                                "851750165914",
                                docNo="8604510293",
                                docDate="06-10-2026",
                                validUpto="20/12/2099 11:59:00 PM",
                                totInvValue=725944.0,
                                fromTrdName="PATANJALI FOODS LTD BIHAR",
                                toTrdName="VIJAY ENTERPRISES",
                            ),
                        },
                    )
                if ewb_no == "851750165915":
                    return httpx.Response(
                        200,
                        json={
                            "status": 1,
                            "response": _sample_ewb_response(
                                "851750165915",
                                docNo="8604510294",
                                docDate="06-10-2026",
                                validUpto="20/12/2099 11:59:00 PM",
                                totInvValue=500000.0,
                                fromTrdName="PATANJALI FOODS LTD BIHAR",
                                toTrdName="VIJAY ENTERPRISES",
                            ),
                        },
                    )
                if ewb_no == "851750165999":
                    return httpx.Response(200, json={"status": 0, "errorList": [{"field": "357"}], "message": "Could not retrieve eway bill details"})
            if p.endswith("/ewb/data"):
                return httpx.Response(200, json={"status": 0, "message": "No data found"})
            return httpx.Response(404)

        # Case 1: Patanjali INVOICE DETAILS table with 1 EWB (like sugauli4606.pdf) & no separate EWB page
        async def _run_pat_single():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_tbl)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    main.canonicalize_extracted_data({
                        "grno": "9421763",
                        "grdt": "06-10-2026",
                        "Customer Name *": "Patanjali Parivahan Private Limited",
                        "invoiceno": "8604510293",
                        "invoiedt": "06-10-2026",
                        "valgoods": "725944",
                        "ewaybillno": "851750165914",
                    }),
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                )

        enr_1, meta_1 = asyncio.run(_run_pat_single())
        self.assertEqual(meta_1["status"], "success")
        self.assertEqual(enr_1["cngr *"], "PATANJALI FOODS LTD BIHAR")
        self.assertEqual(enr_1["cnge *"], "VIJAY ENTERPRISES")
        self.assertEqual(meta_1["ewaybill_items"][0]["verification"]["invoice_no"], "verified")
        self.assertEqual(meta_1["ewaybill_items"][0]["verification"]["invoice_date"], "verified")
        self.assertEqual(meta_1["ewaybill_items"][0]["verification"]["invoice_value"], "verified")

        # Case 2: Multi-row INVOICE DETAILS table with duplicate EWB across pages -> deduplicated & aligned
        async def _run_pat_multi():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_tbl)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    main.canonicalize_extracted_data({
                        "grno": "9421764",
                        "grdt": "06-10-2026",
                        "Customer Name *": "Patanjali Parivahan Private Limited",
                        "invoiceno": "8604510293, 8604510294",
                        "invoiedt": "06-10-2026, 06-10-2026",
                        "valgoods": "1225944",
                        "ewaybillno": "851750165914, 851750165915, 851750165914",
                    }),
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                )

        enr_2, meta_2 = asyncio.run(_run_pat_multi())
        self.assertEqual(enr_2["ewaybillno"], "851750165914, 851750165915")
        self.assertEqual(enr_2["valgoods"], "725944, 500000")
        self.assertEqual(meta_2["ewaybill_items"][0]["verification"]["invoice_no"], "verified")
        self.assertEqual(meta_2["ewaybill_items"][1]["verification"]["invoice_no"], "verified")

        # Case 3: Multi-row INVOICE DETAILS table where one API lookup fails -> OCR invoice preserved
        async def _run_pat_fail():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(h_tbl)) as c:
                return await easywaybill_service.enrich_ocr_result(
                    main.canonicalize_extracted_data({
                        "grno": "9421765",
                        "grdt": "06-10-2026",
                        "Customer Name *": "Patanjali Parivahan Private Limited",
                        "invoiceno": "8604510293, INV-KEEP-999",
                        "invoiedt": "06-10-2026, 07-10-2026",
                        "valgoods": "1000000",
                        "ewaybillno": "851750165914, 851750165999",
                    }),
                    config=cfg,
                    session_manager=mgr,
                    client=c,
                )

        enr_3, meta_3 = asyncio.run(_run_pat_fail())
        self.assertEqual(meta_3["status"], "partial_success")
        self.assertEqual(meta_3["ewaybill_items"][1]["invoice_no"], "INV-KEEP-999")
        self.assertEqual(meta_3["ewaybill_items"][1]["invoice_date"], "07-10-2026")
        self.assertEqual(meta_3["ewaybill_items"][1]["invoice_value"], "")
        self.assertEqual(meta_3["ewaybill_items"][1]["updated_fields"], [])
        self.assertEqual(enr_3["valgoods"], "1000000")
        self.assertEqual(enr_3["invoiceno"], "8604510293, INV-KEEP-999")

    def test_excel_location_columns_strip_state_code_suffix_only_on_export(self):
        from openpyxl import load_workbook

        # Direct helper verification across required patterns and edge cases
        cases = [
            ("BENGALURU-(KA)", "BENGALURU"),
            ("MUMBAI-(MH)", "MUMBAI"),
            ("DELHI-(DL)", "DELHI"),
            ("PUNE - (MH)", "PUNE"),
            ("KANAGALACKA", "KANAGALACKA"),
            ("NAVI-MUMBAI-(MH)", "NAVI-MUMBAI"),
            ("HARIDWAR-PLANT", "HARIDWAR-PLANT"),
            ("TEPLA (TT)", "TEPLA (TT)"),
            ("  BENGALURU - (KA)  ", "BENGALURU"),
            ("mumbai-(mh)", "mumbai"),
            ("", ""),
            ("   ", ""),
            (None, ""),
            ("null", ""),
        ]
        for raw, expected in cases:
            self.assertEqual(main._strip_state_code_suffix(raw), expected, msg=f"raw={raw!r}")

        # Internal canonicalized record must NOT be mutated
        raw_input = {
            "grno": "29356",
            "grdt": "29-09-2026",
            "Customer Name *": "Global Marketing",
            "cngr *": "Unicharm India Pvt Ltd.",
            "cnge *": "GLOBAL MARKETING-PUNJAB TT",
            "Vehicle No *": "RJ32GE4379",
            "freight  *": "1200",
            "orgrefcode": "DELHI-(DL)",
            "destrefcode": "BENGALURU-(KA)",
            "PickupPoint": "PUNE - (MH)",
            "DeliveryPoint": "NAVI-MUMBAI-(MH)",
        }
        canonical = main.canonicalize_extracted_data(dict(raw_input))
        self.assertEqual(canonical["orgrefcode"], "DELHI-(DL)")
        self.assertEqual(canonical["destrefcode"], "BENGALURU-(KA)")
        self.assertEqual(canonical["PickupPoint"], "PUNE - (MH)")
        self.assertEqual(canonical["DeliveryPoint"], "NAVI-MUMBAI-(MH)")

        # Actual generated 58-column Excel file check
        doc_row1 = {**raw_input}
        doc_row2 = {
            "grno": "29357",
            "grdt": "29-09-2026",
            "Customer Name *": "Global Marketing",
            "cngr *": "Unicharm India Pvt Ltd.",
            "cnge *": "GLOBAL MARKETING-PUNJAB TT",
            "Vehicle No *": "RJ32GE4379",
            "freight  *": "1500",
            "orgrefcode": "MUMBAI-(MH)",
            "destrefcode": "KANAGALACKA",
            "PickupPoint": "TEPLA (TT)",
            "DeliveryPoint": "",
        }
        _, file_bytes, _, _ = main._build_workbook_for_docs(
            [
                main.SingleDocumentExport(filename="r1.pdf", document_title="R1", data=doc_row1),
                main.SingleDocumentExport(filename="r2.pdf", document_title="R2", data=doc_row2),
            ],
            format_type="gr_bnf_58",
            include_audit_meta=False,
        )
        read_wb = load_workbook(BytesIO(file_bytes))
        ws = read_wb.active
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        self.assertEqual(len(headers), 58)
        col_idx = {h: i + 1 for i, h in enumerate(headers)}

        self.assertEqual(ws.cell(row=2, column=col_idx["Origen"]).value, "DELHI")
        self.assertEqual(ws.cell(row=2, column=col_idx["Destination"]).value, "BENGALURU")
        self.assertEqual(ws.cell(row=2, column=col_idx["PickupPoint"]).value, "PUNE")
        self.assertEqual(ws.cell(row=2, column=col_idx["DeliveryPoint"]).value, "NAVI-MUMBAI")

        self.assertEqual(ws.cell(row=3, column=col_idx["Origen"]).value, "MUMBAI")
        self.assertEqual(ws.cell(row=3, column=col_idx["Destination"]).value, "KANAGALACKA")
        self.assertEqual(ws.cell(row=3, column=col_idx["PickupPoint"]).value, "TEPLA (TT)")
        # Explicit empty DeliveryPoint falls back to Destination ('KANAGALACKA') in get_val, or None if no dest
        self.assertEqual(ws.cell(row=3, column=col_idx["DeliveryPoint"]).value, "KANAGALACKA")
        # Consignee with internal hyphen remains untouched
        self.assertEqual(ws.cell(row=2, column=col_idx["Consignee"]).value, "GLOBAL MARKETING-PUNJAB TT")

    def test_cargo_details_duplicate_invoice_value_removed_and_web_saved_to_excel(self):
        from openpyxl import load_workbook

        html_path = os.path.join(CURRENT_DIR, "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()

        goods_start = html.index('id="tabContent_goods"')
        other_start = html.index('id="tabContent_other"')
        goods_html = html[goods_start:other_start]
        other_html = html[other_start : html.index("</section>", other_start)]

        # 1) Cargo Details must not render duplicate Invoice Value (₹) / edit_valgoods; pmark spans full width cleanly
        self.assertNotIn('id="edit_valgoods"', goods_html)
        self.assertNotIn("Invoice Value", goods_html)
        self.assertIn('class="sm:col-span-2"', goods_html[goods_html.index("Description of Goods") : goods_html.index('id="edit_pmark"')])

        # 2) Other Details keeps hidden compatibility bridge & dynamic table Invoice Value (₹)
        self.assertIn('<input type="hidden" id="edit_valgoods" />', other_html)
        self.assertIn("Invoice Value (₹)", html[html.index("function renderEwbItemsTableWeb") : html.index("function toggleEwbRowExpandWeb")])

        # 3) All <script> blocks pass node --check
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        js_tmp = os.path.join(self._tmp_dir.name, "web_cargo_check.js")
        with open(js_tmp, "w", encoding="utf-8") as wf:
            wf.write("\n".join(scripts))
        chk = subprocess.run(["node", "--check", js_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        # 4) Runtime Node VM check of EWB fallback + manual valgoods edit + single/multi EWB + Excel BNF row
        fn_ewb_start = html.index("const EWB_STATUS_META_WEB =")
        fn_ewb_end = html.index("function renderEwaybillStatusWeb", fn_ewb_start)
        m_clean = re.search(r"function cleanKeyStr\([\s\S]*?^\s{4}\}", html, re.M).group(0)
        m_strip = re.search(r"function stripStateCodeSuffixWeb\([\s\S]*?^\s{4}\}", html, re.M).group(0)
        m_cols = re.search(r"const BNF_49_COLUMNS = \[[\s\S]*?\];", html).group(0)
        m_get = re.search(r"function getBnfFieldValue\(data, fieldKey\) \{[\s\S]*?^\s{4}\}", html, re.M).group(0)
        vm_js = os.path.join(self._tmp_dir.name, "web_valgoods_vm.js")
        with open(vm_js, "w", encoding="utf-8") as rf:
            rf.write(
                """
const assert = require('assert');
const vm = require('vm');
const mkEl = () => ({ value: '', classList: { add: () => {}, remove: () => {}, contains: () => false } });
const domStore = {
  edit_valgoods: mkEl(),
  edit_eway: mkEl(),
  edit_invno: mkEl(),
  edit_invdt: mkEl(),
  edit_validupto: mkEl(),
  ewbCountBadgeWeb: { textContent: '' }
};
let vmFetchCalls = 0;
const ctx = {
  console, setTimeout, clearTimeout,
  window: {},
  navigator: { onLine: true },
  isPopulatingEditFormWeb: false,
  fetch: async () => { vmFetchCalls += 1; return { ok: false, status: 500, json: async () => ({}) }; },
  document: {
    getElementById: (id) => domStore[id] || null,
    querySelector: () => null,
    querySelectorAll: () => []
  },
  requestAnimationFrame: (cb) => cb(),
  escapeHtmlStr: (s) => String(s ?? ''),
  normalizeFieldTokenWeb: (s) => String(s ?? '').trim().toLowerCase(),
  formatDdMmYyyyWeb: (s) => String(s ?? '').trim(),
  formatDateOrListDdMmYyyyWeb: (s) => String(s ?? '').trim(),
  formatEwbValidUptoWeb: (s) => String(s ?? '').trim(),
  sanitizeEwbValidUptoWeb: (s) => String(s ?? '').trim(),
  sanitizeEwbValidUptoOrListWeb: (s) => String(s ?? '').trim(),
  getBranchNameForCounterWeb: () => '',
  formatValidDdMmYyyyWeb: (v) => v || '',
  computeTransitDaysFromGrAndEwbWeb: () => '',
  resolveLoadingStartDateWeb: () => '',
  computeExpectedDeliveryDateWeb: () => '',
  parseStrictTime24hWeb: () => false,
  formatTimeHhMmWeb: (v) => v || '',
  parseValidDateObjWeb: () => null,
  renderEwaybillStatusWeb: () => {},
  renderEwbItemsTableWeb: () => {},
  updateStep2FieldHighlightByIdWeb: () => {},
  recomputeAutoFieldsOnEditFormWeb: () => {},
  syncEwbStateAndSaveDebouncedWeb: () => {},
  applyEwbLookupMetadataWeb: () => {},
  saveUserBatches: () => {},
  activeItem: null,
  verifiedBatch: []
};
vm.createContext(ctx);
vm.runInContext(
  """
                + repr(
                    "\n".join(
                        [
                            html[fn_ewb_start:fn_ewb_end],
                            m_clean,
                            m_strip,
                            m_cols,
                            m_get,
                            "this.STEP2_INPUT_CONFIG = " + re.search(r"const STEP2_INPUT_CONFIG = \[[\s\S]*?\];", html).group(0).replace("const STEP2_INPUT_CONFIG =", "") + ";",
                        ]
                    )
                )
                + """ + "\\nthis._buildFallback = buildEwbItemsFallbackFromDataWeb; this._sync = syncEwbRowsToSummaryWeb; this._onInput = onEwbRowFieldInputWeb; this._fetch = fetchSingleEwbRowWeb; this._mode = getEwbRowActionModeWeb; this._updateBadge = updateEwbTableFooterAndBadgeWeb; this._getBnf = getBnfFieldValue; this._cols = BNF_49_COLUMNS;",
  ctx
);

// Case A: OCR-only valgoods with no EWB or invoice creates editable row in Other Details
const rowsOcrOnly = ctx._buildFallback({ valgoods: '450000' }, '', null);
assert.strictEqual(rowsOcrOnly.length, 1);
assert.strictEqual(rowsOcrOnly[0].invoice_value, '450000');

// Case B: Multi-EWB with failed API row allows manual Invoice Value entry and preserves green API row + ValueOfGoods
ctx.activeItem = {
  id: 'item-multi',
  data: { ewaybillno: '102564716297, 142564716299', invoiceno: 'INV-1, INV-2', valgoods: '651591' },
  ewaybill_enrichment: {
    status: 'partial_success',
    updated_fields: ['invoiceno', 'valgoods'],
    ewaybill_items: [
      { index: 1, ewaybill_no: '102564716297', invoice_no: 'INV-1', invoice_value: '651591', status: 'success', updated_fields: ['invoice_value'] },
      { index: 2, ewaybill_no: '142564716299', invoice_no: 'INV-2', invoice_value: '', status: 'not_found', updated_fields: [] }
    ]
  }
};
const dummyEl = { value: '261274', classList: { add: () => {}, remove: () => {} } };
ctx._onInput(1, 'invoice_value', dummyEl);
assert.strictEqual(ctx.activeItem.data.valgoods, '651591, 261274');
assert.strictEqual(domStore.edit_valgoods.value, '651591, 261274');
const xlRow = ctx._cols.map((c) => ctx._getBnf(ctx.activeItem.data, c));
assert.strictEqual(xlRow[ctx._cols.indexOf('ValueOfGoods')], '651591, 261274');

// Case C: Single row cleared explicitly updates hidden edit_valgoods & d['valgoods'] cleanly
ctx.activeItem = {
  id: 'item-single',
  data: { ewaybillno: '731674153876', valgoods: '50000' },
  ewaybill_enrichment: {
    status: 'not_found',
    updated_fields: [],
    ewaybill_items: [{ index: 1, ewaybill_no: '731674153876', invoice_value: '50000', status: 'not_found', updated_fields: [] }]
  }
};
domStore.edit_valgoods.value = '50000';
ctx._onInput(0, 'invoice_value', { value: '75000', classList: { add: () => {}, remove: () => {} } });
assert.strictEqual(domStore.edit_valgoods.value, '75000');
ctx._onInput(0, 'invoice_value', { value: '', classList: { add: () => {}, remove: () => {} } });
assert.strictEqual(ctx.activeItem.data.valgoods, '');
assert.strictEqual(domStore.edit_valgoods.value, '');

// Case D: Completely empty LR renders 1 empty editable row, counts 0 E-Way Bills, never calls API, and exports manual invoice fields
(async () => {
  ctx.activeItem = {
    id: 'item-empty',
    data: { grno: 'LR-EMPTY', grdt: '10-12-2026' },
    ewaybill_enrichment: null
  };
  ctx._updateBadge();
  assert.strictEqual(ctx.activeItem.ewaybill_enrichment.ewaybill_items.length, 1);
  assert.strictEqual(domStore.ewbCountBadgeWeb.textContent, '0 E-Way Bills');
  assert.strictEqual(ctx._mode(ctx.activeItem.ewaybill_enrichment.ewaybill_items[0], false), 'none');
  await ctx._fetch(0);
  assert.strictEqual(vmFetchCalls, 0);

  ctx._onInput(0, 'invoice_no', { value: 'MAN-INV-1', classList: { add: () => {}, remove: () => {} } });
  ctx._onInput(0, 'invoice_date', { value: '10-12-2026', classList: { add: () => {}, remove: () => {} } });
  ctx._onInput(0, 'invoice_value', { value: '48500', classList: { add: () => {}, remove: () => {} } });
  assert.strictEqual(vmFetchCalls, 0);
  assert.strictEqual(ctx.activeItem.data.ewaybillno, '');
  assert.strictEqual(ctx.activeItem.data.invoiceno, 'MAN-INV-1');
  assert.strictEqual(ctx.activeItem.data.invoiedt, '10-12-2026');
  assert.strictEqual(ctx.activeItem.data.valgoods, '48500');
  assert.strictEqual(domStore.edit_valgoods.value, '48500');
  const xlManualRow = ctx._cols.map((c) => ctx._getBnf(ctx.activeItem.data, c));
  assert.strictEqual(xlManualRow[ctx._cols.indexOf('EwayBillNo')], '');
  assert.strictEqual(xlManualRow[ctx._cols.indexOf('InvoiceNo')], 'MAN-INV-1');
  assert.strictEqual(xlManualRow[ctx._cols.indexOf('InvoieDate')], '10-12-2026');
  assert.strictEqual(xlManualRow[ctx._cols.indexOf('ValueOfGoods')], '48500');
})().catch((e) => { console.error(e); process.exit(1); });
"""
            )
        vm_chk = subprocess.run(["node", vm_js], capture_output=True, text=True)
        self.assertEqual(vm_chk.returncode, 0, vm_chk.stderr + vm_chk.stdout)

        # 5) Actual 58-column Excel workbook output check with updated multi-row & single manual ValueOfGoods
        _, xls_bytes, _, _ = main._build_workbook_for_docs(
            [
                main.SingleDocumentExport(
                    filename="web_manual.pdf",
                    document_title="Manual",
                    data={
                        "grno": "29356",
                        "grdt": "29-09-2026",
                        "Customer Name *": "Global Marketing",
                        "cngr *": "Unicharm India Pvt Ltd.",
                        "cnge *": "GLOBAL MARKETING-PUNJAB TT",
                        "Vehicle No *": "RJ32GE4379",
                        "freight  *": "1200",
                        "valgoods": "651591, 261274",
                    },
                )
            ],
            format_type="gr_bnf_58",
            include_audit_meta=False,
        )
        ws_out = load_workbook(BytesIO(xls_bytes)).active
        out_hdrs = [ws_out.cell(1, c).value for c in range(1, ws_out.max_column + 1)]
        self.assertEqual(len(out_hdrs), 58)
        self.assertEqual(ws_out.cell(2, out_hdrs.index("ValueOfGoods") + 1).value, "651591, 261274")

    def test_live_ewb_751674273688_locations_vehicle_and_excel_export(self):
        jwt_tok = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        sample_751674273688 = _sample_ewb_response(
            "751674273688",
            ewbNo="751674273688",
            docNo="12608I26-001645",
            docDate="28-09-2026",
            fromGstin="08AABCU0113A1Z7",
            fromTrdName="Unicharm India Pvt Ltd.",
            fromPlace="Neemrana",
            fromPincode="301706",
            toGstin="03AJYPK4522G1Z5",
            toTrdName="GLOBAL MARKETING-PUNJAB TT",
            toPlace="Rajpura",
            toPincode="140417",
            totalValue=1271898.0,
            totInvValue=1335493.0,
            transMode="5",
            vehicleNo="",
            ewbDate="28/09/2026 05:14:00 AM",
            validUpto="10/12/2026 11:59:00 PM",
            vehicleDetails=[
                {
                    "ewbNo": "751674273688",
                    "vehicleNo": "",
                    "transMode": "5",
                    "reasonCode": "4",
                    "reasonRem": "In Transit",
                    "enteredDate": "03/12/2026 04:15:00 PM",
                    "canceled": False,
                },
                {
                    "ewbNo": "751674273688",
                    "vehicleNo": "",
                    "transMode": "5",
                    "reasonCode": "4",
                    "reasonRem": "In Transit",
                    "enteredDate": "06/12/2026 04:27:00 PM",
                    "canceled": False,
                },
                {
                    "ewbNo": "751674273688",
                    "vehicleNo": "NL01AF1465",
                    "transMode": "1",
                    "transDocNo": "32549",
                    "transDocDate": "28/09/2026",
                    "enteredDate": "28/09/2026 05:14:00 AM",
                    "canceled": False,
                },
            ],
        )

        def handler(request: httpx.Request) -> httpx.Response:
            p = request.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "630"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAKCB8385Q1ZM"}]})
            return httpx.Response(200, json={"status": 1, "response": sample_751674273688})

        ocr_in = {
            "grno": "32549",
            "grdt": "28-09-2026",
            "Customer Name *": "Global Marketing",
            "orgrefcode": "OLD OCR ORIGIN",
            "destrefcode": "OLD OCR DEST",
            "PickupPoint": "OLD OCR PICKUP",
            "DeliveryPoint": "OLD OCR DELIVERY",
            "Vehicle No *": "OLD1234",
            "ewaybillno": "751674273688",
        }

        async def _run():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    ocr_in, config=cfg, session_manager=mgr, client=client
                )

        enriched, meta = asyncio.run(_run())
        self.assertEqual(meta["status"], "success")
        self.assertEqual(enriched["orgrefcode"], "Neemrana")
        self.assertEqual(enriched["Origen"], "Neemrana")
        self.assertEqual(enriched["destrefcode"], "Rajpura")
        self.assertEqual(enriched["Destination"], "Rajpura")
        self.assertEqual(enriched["PickupPoint"], "Neemrana")
        self.assertEqual(enriched["DeliveryPoint"], "Rajpura")
        self.assertEqual(enriched["Vehicle No *"], "NL01AF1465")
        self.assertEqual(enriched["vehno"], "NL01AF1465")
        self.assertEqual(enriched["Customer Name *"], "Global Marketing")
        for expected_key in ("orgrefcode", "destrefcode", "PickupPoint", "DeliveryPoint", "Vehicle No *"):
            self.assertIn(expected_key, meta["updated_fields"])
            self.assertIn(expected_key, meta["api_field_values"])

        # Manual overrides preserved & excluded from updated_fields
        async def _run_manual():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    {
                        **ocr_in,
                        "orgrefcode": "MANUAL ORIGIN",
                        "Vehicle No *": "RJ09ZZ9999",
                    },
                    manual_fields={"orgrefcode", "Vehicle No *"},
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )

        m_enriched, m_meta = asyncio.run(_run_manual())
        self.assertEqual(m_meta["status"], "partial_success")
        self.assertEqual(m_enriched["orgrefcode"], "MANUAL ORIGIN")
        self.assertEqual(m_enriched["Vehicle No *"], "RJ09ZZ9999")
        self.assertNotIn("orgrefcode", m_meta["updated_fields"])
        self.assertNotIn("Vehicle No *", m_meta["updated_fields"])
        self.assertEqual(m_enriched["destrefcode"], "Rajpura")
        self.assertEqual(m_enriched["DeliveryPoint"], "Rajpura")
        self.assertIn("destrefcode", m_meta["updated_fields"])

        # Actual 58-column Excel workbook export preserves structure & strips state codes only in Excel
        _, xls_bytes, _, _ = main._build_workbook_for_docs(
            [
                main.SingleDocumentExport(
                    filename="751674273688.pdf",
                    document_title="751674273688",
                    data={**enriched, "freight  *": "1200"},
                ),
                main.SingleDocumentExport(
                    filename="state_suffix.pdf",
                    document_title="Suffix",
                    data={
                        **enriched,
                        "freight  *": "1200",
                        "orgrefcode": "NEEMRANA-(RJ)",
                        "destrefcode": "RAJPURA - (PB)",
                        "PickupPoint": "NEEMRANA-(RJ)",
                        "DeliveryPoint": "RAJPURA - (PB)",
                    },
                ),
            ],
            format_type="gr_bnf_58",
            include_audit_meta=False,
        )
        ws = main.openpyxl.load_workbook(BytesIO(xls_bytes)).active
        hdrs = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        self.assertEqual(len(hdrs), 58)
        self.assertEqual(ws.cell(2, hdrs.index("Origen") + 1).value, "Neemrana")
        self.assertEqual(ws.cell(2, hdrs.index("Destination") + 1).value, "Rajpura")
        self.assertEqual(ws.cell(2, hdrs.index("PickupPoint") + 1).value, "Neemrana")
        self.assertEqual(ws.cell(2, hdrs.index("DeliveryPoint") + 1).value, "Rajpura")
        self.assertEqual(ws.cell(2, hdrs.index("VehicleNo") + 1).value, "NL01AF1465")
        self.assertEqual(ws.cell(3, hdrs.index("Origen") + 1).value, "NEEMRANA")
        self.assertEqual(ws.cell(3, hdrs.index("Destination") + 1).value, "RAJPURA")
        self.assertEqual(ws.cell(3, hdrs.index("PickupPoint") + 1).value, "NEEMRANA")
        self.assertEqual(ws.cell(3, hdrs.index("DeliveryPoint") + 1).value, "RAJPURA")

    def test_vehicle_and_location_edge_cases_and_multi_ewb_agreement(self):
        extract_veh = easywaybill_service._extract_current_vehicle_no
        # 1. Newer non-cancelled Rail mode after older Road entry -> never fall back to old truck
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "5",
                    "vehicleNo": "",
                    "vehicleDetails": [
                        {"vehicleNo": "MH12AB1234", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False},
                        {"vehicleNo": "", "transMode": "2", "enteredDate": "02/10/2026 10:00:00 AM", "canceled": False},
                        {"vehicleNo": "", "transMode": "5", "reasonCode": "4", "reasonRem": "In Transit", "enteredDate": "03/10/2026 11:00:00 AM", "canceled": False},
                    ],
                }
            ),
            "",
        )
        # 2. Newer Road move cleared vehicle -> do not revert to older truck
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "5",
                    "vehicleNo": "",
                    "vehicleDetails": [
                        {"vehicleNo": "MH12OLD1111", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False},
                        {"vehicleNo": "", "transMode": "1", "enteredDate": "02/10/2026 10:00:00 AM", "canceled": False},
                        {"vehicleNo": "", "transMode": "5", "reasonCode": "4", "enteredDate": "03/10/2026 11:00:00 AM", "canceled": False},
                    ],
                }
            ),
            "",
        )
        # 3. Cancelled newer road move ignored in favor of latest valid non-cancelled road entry
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "5",
                    "vehicleNo": "",
                    "vehicleDetails": [
                        {"vehicleNo": "KA01AA1111", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False},
                        {"vehicleNo": "KA02BB2222", "transMode": "1", "enteredDate": "02/10/2026 10:00:00 AM", "canceled": False},
                        {"vehicleNo": "KA99XX9999", "transMode": "1", "enteredDate": "03/10/2026 10:00:00 AM", "canceled": True},
                        {"vehicleNo": "", "transMode": "5", "reasonCode": "4", "enteredDate": "04/10/2026 11:00:00 AM", "canceled": False},
                    ],
                }
            ),
            "KA02BB2222",
        )
        # 4. Road entry (transMode=1) with reasonCode=4 (First Time per EasyWayBill API Annexure)
        # must NEVER be misclassified as In Transit:
        #   - Road + reasonCode=4 + empty vehicleNo after older truck -> cleared, returns ""
        #   - Road + reasonCode=4 + valid vehicleNo -> returns that valid vehicleNo
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "1",
                    "vehicleNo": "",
                    "vehicleDetails": [
                        {"vehicleNo": "MH12OLD1111", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False},
                        {"vehicleNo": "", "transMode": "1", "reasonCode": "4", "enteredDate": "02/10/2026 10:00:00 AM", "canceled": False},
                    ],
                }
            ),
            "",
        )
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "1",
                    "vehicleNo": "",
                    "vehicleDetails": [
                        {"vehicleNo": "NL01AF1465", "transMode": "1", "reasonCode": "4", "enteredDate": "28/09/2026 05:14:00 AM", "canceled": False},
                    ],
                }
            ),
            "NL01AF1465",
        )
        # 5. Outdated top-level vehicleNo must NEVER override a newer valid vehicle or cleared vehicle in vehicleDetails
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "1",
                    "vehicleNo": "MH12OLD1111",
                    "vehicleDetails": [
                        {"vehicleNo": "MH12OLD1111", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False},
                        {"vehicleNo": "MH14NEW2222", "transMode": "1", "enteredDate": "02/10/2026 10:00:00 AM", "canceled": False},
                    ],
                }
            ),
            "MH14NEW2222",
        )
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "5",
                    "vehicleNo": "MH12OLD1111",
                    "vehicleDetails": [
                        {"vehicleNo": "MH12OLD1111", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False},
                        {"vehicleNo": "MH14NEW2222", "transMode": "1", "enteredDate": "02/10/2026 10:00:00 AM", "canceled": False},
                        {"vehicleNo": "", "transMode": "5", "reasonCode": "4", "reasonRem": "In Transit", "enteredDate": "03/10/2026 11:00:00 AM", "canceled": False},
                    ],
                }
            ),
            "MH14NEW2222",
        )
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "1",
                    "vehicleNo": "MH12OLD1111",
                    "vehicleDetails": [
                        {"vehicleNo": "MH12OLD1111", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False},
                        {"vehicleNo": "", "transMode": "1", "reasonCode": "2", "enteredDate": "02/10/2026 10:00:00 AM", "canceled": False},
                    ],
                }
            ),
            "",
        )
        # 6. Top-level Rail/Air/Ship, In Transit with no road history, or All-Cancelled -> empty
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "2",
                    "vehicleNo": "",
                    "vehicleDetails": [{"vehicleNo": "KA01AA1111", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False}],
                }
            ),
            "",
        )
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "5",
                    "vehicleNo": "KA01STALE11",
                    "vehicleDetails": [{"vehicleNo": "", "transMode": "5", "reasonRem": "In Transit", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": False}],
                }
            ),
            "",
        )
        self.assertEqual(
            extract_veh(
                {
                    "transMode": "5",
                    "vehicleNo": "",
                    "vehicleDetails": [{"vehicleNo": "KA01AA1111", "transMode": "1", "enteredDate": "01/10/2026 09:00:00 AM", "canceled": True}],
                }
            ),
            "",
        )

        # 5. Empty/invalid API locations preserve OCR & Multi-EWB agrees only on non-conflicting fields
        jwt_tok = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        ewb_map = {
            "102564716297": _sample_ewb_response(
                "102564716297", fromPlace="  ", toPlace="Rajpura", transMode="5", vehicleNo="",
                vehicleDetails=[{"vehicleNo": "NL01AF1465", "transMode": "1", "enteredDate": "28/09/2026 05:14:00 AM", "canceled": False}],
            ),
            "142564716299": _sample_ewb_response(
                "142564716299", fromPlace="301706", toPlace="Rajpura", transMode="1", vehicleNo="RJ32GE4379",
                vehicleDetails=[{"vehicleNo": "RJ32GE4379", "transMode": "1", "enteredDate": "29/09/2026 05:14:00 AM", "canceled": False}],
            ),
        }

        def handler_multi(request: httpx.Request) -> httpx.Response:
            p = request.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "630"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAKCB8385Q1ZM"}]})
            ewb_q = request.url.params.get("ewbNo", "")
            return httpx.Response(200, json={"status": 1, "response": ewb_map[ewb_q]})

        async def _run_multi():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_multi)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    {
                        "grno": "5001",
                        "grdt": "29-09-2026",
                        "Customer Name *": "Global Marketing",
                        "orgrefcode": "OCR_KEEP_ORG",
                        "destrefcode": "OCR_OLD_DEST",
                        "PickupPoint": "OCR_KEEP_PICKUP",
                        "DeliveryPoint": "OCR_OLD_DELIV",
                        "Vehicle No *": "OCR_KEEP_VEH",
                        "ewaybillno": "102564716297, 142564716299",
                    },
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )

        multi_enriched, multi_meta = asyncio.run(_run_multi())
        # fromPlace invalid ("  ", "301706") & Vehicle No * conflicting ("NL01AF1465" vs "RJ32GE4379") -> OCR kept
        self.assertEqual(multi_enriched["orgrefcode"], "OCR_KEEP_ORG")
        self.assertEqual(multi_enriched["PickupPoint"], "OCR_KEEP_PICKUP")
        self.assertEqual(multi_enriched["Vehicle No *"], "OCR_KEEP_VEH")
        self.assertNotIn("orgrefcode", multi_meta["updated_fields"])
        self.assertNotIn("PickupPoint", multi_meta["updated_fields"])
        self.assertNotIn("Vehicle No *", multi_meta["updated_fields"])
        # toPlace agreed across both EWBs ("Rajpura") -> updated + highlighted
        self.assertEqual(multi_enriched["destrefcode"], "Rajpura")
        self.assertEqual(multi_enriched["DeliveryPoint"], "Rajpura")
        self.assertIn("destrefcode", multi_meta["updated_fields"])
        self.assertIn("DeliveryPoint", multi_meta["updated_fields"])

        # 6. Original business logic preserved on /api/ewaybill/lookup (no new Collection Station / Dept / Counter / Branch logic)
        async def _mock_lookup_mumbai(data, **_kwargs):
            updated = dict(data)
            updated["orgrefcode"] = "Mumbai"
            updated["Origen"] = "Mumbai"
            updated["PickupPoint"] = "Mumbai"
            updated["destrefcode"] = "Rajpura"
            updated["Destination"] = "Rajpura"
            updated["DeliveryPoint"] = "Rajpura"
            updated["Vehicle No *"] = "NL01AF1465"
            updated["Valid Upto"] = "02-10-2026"
            return updated, easywaybill_service.build_enrichment_meta(
                "success",
                ewaybill_no="751674273688",
                updated_fields=["orgrefcode", "PickupPoint", "destrefcode", "DeliveryPoint", "Vehicle No *", "Valid Upto"],
                api_field_values={
                    "orgrefcode": "Mumbai",
                    "PickupPoint": "Mumbai",
                    "destrefcode": "Rajpura",
                    "DeliveryPoint": "Rajpura",
                    "Vehicle No *": "NL01AF1465",
                    "Valid Upto": "02-10-2026",
                },
            )

        with patch.object(main.auth_service, "get_session_user", return_value={"mobile": "9999999999"}), \
             patch.object(main.easywaybill_service, "enrich_ocr_result", side_effect=_mock_lookup_mumbai):
            lookup_out = asyncio.run(
                main.lookup_ewaybill_details(
                    main.EwayBillLookupRequest(
                        ewaybill_no="751674273688",
                        current_data={
                            "grdt": "28-09-2026",
                            "Customer Name *": "Custom Client",
                            "Depatment Name": "",
                            "Counter": "",
                            "Branch": "",
                            "collectionstncode": "",
                        },
                        manual_fields=[],
                        client_source="web",
                    ),
                    request=_FakeWebRequest(),
                    authorization="Bearer valid_tok",
                )
            )
            self.assertEqual(lookup_out["data"]["Depatment Name"], "")
            self.assertEqual(lookup_out["data"]["Counter"], "")
            self.assertEqual(lookup_out["data"]["Branch"], "")
            self.assertEqual(lookup_out["data"]["collectionstncode"], "")
            self.assertEqual(lookup_out["data"]["Customer Name *"], "Custom Client")
            self.assertEqual(lookup_out["data"]["Transit Days"], "4")
            self.assertEqual(lookup_out["data"]["ExpectedDeliveryDate"], "02-10-2026")

        # 7. Canonical values never overwritten by stale legacy aliases in Excel normalization or _sync_alias_if_present
        canonical_only = {"orgrefcode": "Neemrana", "PickupPoint": "Neemrana", "Vehicle No *": "NL01AF1465"}
        easywaybill_service._apply_field_aliases(canonical_only, "orgrefcode", "Jaipur")
        easywaybill_service._apply_field_aliases(canonical_only, "PickupPoint", "Jaipur")
        easywaybill_service._apply_field_aliases(canonical_only, "Vehicle No *", "RJ32GE4379")
        for unexpected in ("org", "from", "origin", "pickup_point", "pickuppoint", "Vehicle No", "vehicle_no", "truckno"):
            self.assertNotIn(unexpected, canonical_only)

        stale_saved = {
            "grno": "5009",
            "grdt": "29-09-2026",
            "Customer Name *": "Global Marketing",
            "orgrefcode": "NEEMRANA-(RJ)",
            "Origen": "STALE_ORG",
            "from": "STALE_FROM",
            "destrefcode": "RAJPURA - (PB)",
            "Destination": "STALE_DEST",
            "to": "STALE_TO",
            "PickupPoint": "NEEMRANA-(RJ)",
            "pickup_point": "STALE_PICKUP_SNAKE",
            "pickuppoint": "STALE_PICKUP_LOWER",
            "DeliveryPoint": "RAJPURA - (PB)",
            "delivery_point": "STALE_DELIV_SNAKE",
            "deliverypoint": "STALE_DELIV_LOWER",
            "Vehicle No *": "NL01AF1465",
            "Vehicle No": "STALE_VEH",
            "freight  *": "1200",
        }
        _, xls_stale = main._build_workbook_for_docs(
            [main.SingleDocumentExport(filename="stale.pdf", document_title="Stale", data=stale_saved)],
            format_type="gr_bnf_58",
            include_audit_meta=False,
        )[:2]
        ws_stale = main.openpyxl.load_workbook(BytesIO(xls_stale)).active
        hdrs_stale = [ws_stale.cell(1, c).value for c in range(1, ws_stale.max_column + 1)]
        self.assertEqual(ws_stale.cell(2, hdrs_stale.index("Origen") + 1).value, "NEEMRANA")
        self.assertEqual(ws_stale.cell(2, hdrs_stale.index("Destination") + 1).value, "RAJPURA")
        self.assertEqual(ws_stale.cell(2, hdrs_stale.index("PickupPoint") + 1).value, "NEEMRANA")
        self.assertEqual(ws_stale.cell(2, hdrs_stale.index("DeliveryPoint") + 1).value, "RAJPURA")
        self.assertEqual(ws_stale.cell(2, hdrs_stale.index("VehicleNo") + 1).value, "NL01AF1465")

    def test_conflicting_multi_ewb_retry_restores_ocr_preserves_manual_and_roundtrips_excel(self):
        """
        Verifies end-to-end conflict handling on Backend & Web:
          - Initial partial failure captures pre-API OCR values (including empty OCR fields) in `ocr_field_values`.
          - Retrying a failed row that fails again never triggers a false conflict.
          - When retried row succeeds with MATCHING values, API values and green borders remain active.
          - When retried row succeeds with CONFLICTING values (even after save & reopen via cloud/normalize),
            conflicting fields restore their original OCR values and lose green borders while matching fields
            keep API values & green borders.
          - Manually corrected fields (whether edited before or after conflict) are NEVER overwritten.
          - Full 58-column backend openpyxl & Web getBnfFieldValue exports output restored OCR/manual/agreed values.
        """
        jwt_tok = _make_fake_jwt(datetime.now(timezone.utc) + timedelta(hours=5))
        responses_step1 = {
            "102564716297": (
                200,
                {
                    "status": 1,
                    "response": _sample_ewb_response(
                        "102564716297",
                        fromPlace="Neemrana",
                        toPlace="Rajpura",
                        transMode="1",
                        vehicleNo="NL01AF1465",
                        vehicleDetails=[
                            {
                                "vehicleNo": "NL01AF1465",
                                "transMode": "1",
                                "enteredDate": "08/10/2026 02:30:00 PM",
                                "canceled": False,
                            }
                        ],
                    ),
                },
            ),
            "142564716299": (200, {"status": 0, "errorList": [], "message": "No data found", "response": None}),
        }

        def handler_step1(request: httpx.Request) -> httpx.Response:
            p = request.url.path
            if p.endswith("/auth/initlogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "630"}]}})
            if p.endswith("/auth/completelogin"):
                return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
            if p.endswith("/org/getbusiness"):
                return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAKCB8385Q1ZM"}]})
            ewb_q = request.url.params.get("ewbNo", "")
            code, payload = responses_step1[ewb_q]
            return httpx.Response(code, json=payload)

        ocr_initial = {
            "grno": "5010",
            "grdt": "29-09-2026",
            "Customer Name *": "Global Marketing",
            "orgrefcode": "OCR_ORIGIN",
            "destrefcode": "OCR_DEST",
            "PickupPoint": "OCR_PICKUP",
            "DeliveryPoint": "OCR_DELIV",
            "Vehicle No *": "OCR_VEH",
            "ewaybillno": "102564716297, 142564716299",
            "freight  *": "1200",
        }

        async def _run_step1():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_step1)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    ocr_initial, config=cfg, session_manager=mgr, client=client
                )

        partial_data, partial_meta = asyncio.run(_run_step1())
        self.assertEqual(partial_meta["status"], "partial_success")
        self.assertEqual(partial_data["orgrefcode"], "Neemrana")
        self.assertEqual(partial_data["destrefcode"], "Rajpura")
        self.assertEqual(partial_data["PickupPoint"], "Neemrana")
        self.assertEqual(partial_data["DeliveryPoint"], "Rajpura")
        self.assertEqual(partial_data["Vehicle No *"], "NL01AF1465")
        self.assertEqual(partial_meta["ocr_field_values"]["orgrefcode"], "OCR_ORIGIN")
        self.assertEqual(partial_meta["ocr_field_values"]["destrefcode"], "OCR_DEST")
        self.assertEqual(partial_meta["ocr_field_values"]["PickupPoint"], "OCR_PICKUP")
        self.assertEqual(partial_meta["ocr_field_values"]["DeliveryPoint"], "OCR_DELIV")
        self.assertEqual(partial_meta["ocr_field_values"]["Vehicle No *"], "OCR_VEH")
        self.assertEqual(partial_meta["ewaybill_items"][0]["api_field_values"]["orgrefcode"], "Neemrana")
        self.assertEqual(partial_meta["ewaybill_items"][1]["api_field_values"], {})

        # Empty OCR baseline (Vehicle No * = "") is also preserved explicitly before API fill
        empty_veh_ocr = {**ocr_initial, "Vehicle No *": ""}
        async def _run_empty_veh():
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_step1)) as client:
                return await easywaybill_service.enrich_ocr_result(
                    empty_veh_ocr, config=cfg, session_manager=mgr, client=client
                )
        empty_veh_data, empty_veh_meta = asyncio.run(_run_empty_veh())
        self.assertEqual(empty_veh_data["Vehicle No *"], "NL01AF1465")
        self.assertIn("Vehicle No *", empty_veh_meta["ocr_field_values"])
        self.assertEqual(empty_veh_meta["ocr_field_values"]["Vehicle No *"], "")

        # Persist via cloud service & verify ocr_field_values survives save/reload
        cloud_dir = os.path.join(self._tmp_dir.name, "cloud_db")
        os.makedirs(cloud_dir, exist_ok=True)
        with patch.object(main.user_cloud_service, "CLOUD_DB_DIR", cloud_dir):
            saved_ok = main.user_cloud_service.save_user_active_batch(
                "9999999999",
                [{
                    "id": "repro-1",
                    "filename": "repro.pdf",
                    "data": dict(partial_data),
                    "ewaybill_enrichment": dict(partial_meta),
                    "ewaybill_manual_fields": [],
                }],
            )
            self.assertTrue(saved_ok)
            reloaded_db = main.user_cloud_service.get_user_cloud_data("9999999999")
            reloaded = reloaded_db["active_batch"]
            self.assertEqual(reloaded[0]["ewaybill_enrichment"]["ocr_field_values"]["orgrefcode"], "OCR_ORIGIN")
            self.assertEqual(reloaded[0]["ewaybill_enrichment"]["ocr_field_values"]["Vehicle No *"], "OCR_VEH")

        # Single-row lookups for retry: matching and partial-conflict (dest agrees, org/veh conflict)
        async def _run_row2_lookup(*, from_place: str, to_place: str, veh_no: str):
            def handler_step2(request: httpx.Request) -> httpx.Response:
                p = request.url.path
                if p.endswith("/auth/initlogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "630"}]}})
                if p.endswith("/auth/completelogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
                if p.endswith("/org/getbusiness"):
                    return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAKCB8385Q1ZM"}]})
                return httpx.Response(
                    200,
                    json={
                        "status": 1,
                        "response": _sample_ewb_response(
                            "142564716299",
                            fromPlace=from_place,
                            toPlace=to_place,
                            transMode="1",
                            vehicleNo=veh_no,
                            vehicleDetails=[
                                {
                                    "vehicleNo": veh_no,
                                    "transMode": "1",
                                    "enteredDate": "08/10/2026 03:30:00 PM",
                                    "canceled": False,
                                }
                            ],
                        ),
                    },
                )

            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_step2)) as client:
                row2_snapshot = {
                    **partial_data,
                    "ewaybillno": "142564716299",
                    "invoiceno": "",
                    "invoiedt": "",
                    "Valid Upto": "",
                    "valgoods": "",
                }
                return await easywaybill_service.enrich_ocr_result(
                    row2_snapshot,
                    requested_ewaybill_no="142564716299",
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                    ocr_field_values=partial_meta["ocr_field_values"],
                )

        row2_match_data, row2_match_meta = asyncio.run(_run_row2_lookup(from_place="Neemrana", to_place="Rajpura", veh_no="NL01AF1465"))
        row2_conflict_data, row2_conflict_meta = asyncio.run(_run_row2_lookup(from_place="Tada", to_place="Rajpura", veh_no="RJ32GE4379"))
        self.assertEqual(row2_conflict_meta["ocr_field_values"]["orgrefcode"], "OCR_ORIGIN")

        # Multi-EWB re-lookup on backend with preserved ocr_field_values restores OCR on conflict and protects manual
        async def _run_multi_backend_conflict():
            def handler_multi(request: httpx.Request) -> httpx.Response:
                p = request.url.path
                if p.endswith("/auth/initlogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": "I", "orgs": [{"orgId": "630"}]}})
                if p.endswith("/auth/completelogin"):
                    return httpx.Response(200, json={"status": 1, "response": {"token": jwt_tok}})
                if p.endswith("/org/getbusiness"):
                    return httpx.Response(200, json={"status": 1, "response": [{"gstn": "27AAKCB8385Q1ZM"}]})
                ewb_q = request.url.params.get("ewbNo", "")
                if ewb_q == "102564716297":
                    return handler_step1(request)
                return httpx.Response(
                    200,
                    json={
                        "status": 1,
                        "response": _sample_ewb_response(
                            "142564716299",
                            fromPlace="Tada",
                            toPlace="Rajpura",
                            transMode="1",
                            vehicleNo="RJ32GE4379",
                            vehicleDetails=[{"vehicleNo": "RJ32GE4379", "transMode": "1", "enteredDate": "08/10/2026 03:30:00 PM", "canceled": False}],
                        ),
                    },
                )
            cfg = _make_config()
            mgr = self._new_mgr()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler_multi)) as client:
                edited_snapshot = {**partial_data, "PickupPoint": "MANUAL_PICKUP"}
                return await easywaybill_service.enrich_ocr_result(
                    edited_snapshot,
                    manual_fields={"PickupPoint"},
                    ocr_field_values=partial_meta["ocr_field_values"],
                    config=cfg,
                    session_manager=mgr,
                    client=client,
                )

        be_conflict_data, be_conflict_meta = asyncio.run(_run_multi_backend_conflict())
        self.assertEqual(be_conflict_data["orgrefcode"], "OCR_ORIGIN")
        self.assertEqual(be_conflict_data["Vehicle No *"], "OCR_VEH")
        self.assertEqual(be_conflict_data["PickupPoint"], "MANUAL_PICKUP")
        self.assertEqual(be_conflict_data["destrefcode"], "Rajpura")
        self.assertIn("destrefcode", be_conflict_meta["updated_fields"])
        self.assertNotIn("orgrefcode", be_conflict_meta["updated_fields"])
        self.assertNotIn("Vehicle No *", be_conflict_meta["updated_fields"])

        node_path = shutil.which("node")
        if not node_path:
            self.skipTest("node runtime unavailable")
        html_path = os.path.join(os.path.dirname(__file__), "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as fh:
            html_src = fh.read()

        def _slice_fn(start_marker: str, end_marker: str) -> str:
            s_idx = html_src.index(start_marker)
            e_idx = html_src.index(end_marker, s_idx)
            return html_src[s_idx:e_idx]

        bnf_fn = _slice_fn("function cleanKeyStr(s)", "// --- Application State ---")
        cfg_block = _slice_fn("const STEP2_INPUT_CONFIG = [", "const EWB_STATUS_META_WEB =")
        key_fn = _slice_fn("function getStep2FieldKeyByIdWeb(inputId)", "function normalizeEwbCompareValueWeb")
        ewb_meta_fn = _slice_fn("function normalizeRowUpdatedFieldKeyWeb(rawKey)", "function getStep2FieldKeyByIdWeb")
        cmp_fn = _slice_fn("function normalizeEwbCompareValueWeb(val)", "function getActiveEwbItemsWeb()")
        alias_fn = _slice_fn("function syncSharedFieldAliasesWeb(dataObj, canonicalKey, val)", "async function fetchSingleEwbRowWeb(idx)")
        fetch_row_fn = _slice_fn("async function fetchSingleEwbRowWeb(idx)", "function getActiveEwbProtectedSetWeb()")
        manual_fn = _slice_fn("function handleEwbManualFieldChangeWeb(inputId, newVal)", "async function refreshEwaybillDetailsWeb()")

        retry_js = f"""
const assert = require('assert');
let currentEditTab = 'other';
let isPopulatingEditFormWeb = false;
let masterParties = [];
let masterCounters = [];
let masterBookingCounterRecords = [];
const _ewbRowInFlightKeysWeb = new Set();
const EWB_MAX_RETRY_ATTEMPTS_WEB = 3;
const EWB_STATUS_META_WEB = {{
  success: {{ message: 'OK' }},
  partial_success: {{ message: 'Partial' }},
  server_error: {{ message: 'Err' }},
  refresh_required: {{ message: 'Refresh required' }},
  missing_number: {{ message: 'Missing' }},
  offline: {{ message: 'Offline' }}
}};
const currentUser = {{ token: 'tok' }};
const elements = new Map();
function makeEl(id, extra = {{}}) {{
  const el = Object.assign({{ id, value: '', dataset: {{}}, classList: {{ contains: () => false, add() {{}}, remove() {{}} }} }}, extra);
  elements.set(id, el);
  return el;
}}
const document = {{ getElementById: id => elements.get(id) || null }};
const window = globalThis;
globalThis.requestAnimationFrame = cb => cb();
function getEwbRowRetryCountWeb(row) {{ return row.retry_count || 0; }}
function formatEwbRetryStatusMsgWeb(m) {{ return m; }}
function recordEwbRowFailedAttemptWeb(r, ewb, cnt, st, msg) {{ r.retry_count = cnt; r.status = st; r.message = msg; }}
function renderEwbItemsTableWeb() {{}}
function renderEwaybillStatusWeb() {{}}
function applyEwbHighlightsWeb() {{}}
function syncEditFormToActiveItem() {{}}
function normalizeRetryCountsMapWeb(m) {{ return Object.assign({{}}, m || {{}}); }}
function formatDdMmYyyyWeb(v) {{ return String(v || '').trim(); }}
function sanitizeEwbValidUptoWeb(v) {{ return String(v || '').trim(); }}
function formatDateOrListDdMmYyyyWeb(v) {{ return String(v || '').trim(); }}
function sanitizeEwbValidUptoOrListWeb(v) {{ return String(v || '').trim(); }}
function splitValgoodsListWeb(v) {{ return String(v || '').split(',').map(s => s.trim()).filter(Boolean); }}
function recomputeAggregateEwbStatusWeb() {{ return {{ status: 'partial_success', message: 'Updated' }}; }}
function syncEwbRowsToSummaryWeb() {{}}
function populateEditForm() {{}}
function switchTab() {{}}
function saveUserBatches() {{}}
globalThis.authFetch = (...args) => globalThis.fetch(...args);
{bnf_fn}
{cfg_block}
{key_fn}
{ewb_meta_fn}
{cmp_fn}
{alias_fn}
{fetch_row_fn}
{manual_fn}
let activeItem = null;
let verifiedBatch = [];
function getActiveEwbItemsWeb() {{ return activeItem.ewaybill_enrichment.ewaybill_items; }}

(async () => {{
  // 1. Failed retry alone does NOT treat partial failure as conflict
  activeItem = JSON.parse(JSON.stringify({{
    id: 'repro-1',
    ocrEngine: 'surya_ocr',
    data: {json.dumps(partial_data)},
    record: {json.dumps(partial_data)},
    ewaybill_enrichment: {json.dumps(partial_meta)},
    ewaybill_manual_fields: [],
  }}));
  verifiedBatch = [activeItem];
  globalThis.fetch = async () => ({{ ok: false, status: 500, json: async () => ({{}}) }});
  await fetchSingleEwbRowWeb(1);
  assert.strictEqual(activeItem.data['orgrefcode'], 'Neemrana');
  assert.strictEqual(activeItem.data['Vehicle No *'], 'NL01AF1465');
  assert(activeItem.ewaybill_enrichment.updated_fields.includes('orgrefcode'));

  // 2. Save & Reopen via normalizeEwbEnrichmentMetaWeb preserves ocr_field_values; matching retry agrees & stays green
  activeItem.ewaybill_enrichment = normalizeEwbEnrichmentMetaWeb(activeItem.ewaybill_enrichment, activeItem.data, 'surya_ocr');
  assert.strictEqual(activeItem.ewaybill_enrichment.ocr_field_values['orgrefcode'], 'OCR_ORIGIN');
  globalThis.fetch = async () => ({{
    ok: true,
    status: 200,
    json: async () => ({{ success: true, data: {json.dumps(row2_match_data)}, ewaybill_enrichment: {json.dumps(row2_match_meta)} }}),
  }});
  await fetchSingleEwbRowWeb(1);
  assert.strictEqual(activeItem.data['orgrefcode'], 'Neemrana');
  assert.strictEqual(activeItem.data['Vehicle No *'], 'NL01AF1465');
  assert(activeItem.ewaybill_enrichment.updated_fields.includes('orgrefcode'));
  assert(activeItem.ewaybill_enrichment.updated_fields.includes('Vehicle No *'));

  // 3. After Save & Reopen of partial state, conflicting retry restores OCR values on conflicting fields,
  //    clears green borders, keeps agreed field ('destrefcode'/'DeliveryPoint'), and NEVER overwrites manual edits
  activeItem = JSON.parse(JSON.stringify({json.dumps(reloaded[0])}));
  activeItem.record = activeItem.data;
  activeItem.ocrEngine = 'surya_ocr';
  activeItem.ewaybill_enrichment = normalizeEwbEnrichmentMetaWeb(activeItem.ewaybill_enrichment, activeItem.data, 'surya_ocr');
  verifiedBatch = [activeItem];
  makeEl('edit_pickup_point', {{ value: 'MANUAL_PICKUP' }});
  handleEwbManualFieldChangeWeb('edit_pickup_point', 'MANUAL_PICKUP');
  activeItem.data['PickupPoint'] = 'MANUAL_PICKUP';
  globalThis.fetch = async () => ({{
    ok: true,
    status: 200,
    json: async () => ({{ success: true, data: {json.dumps(row2_conflict_data)}, ewaybill_enrichment: {json.dumps(row2_conflict_meta)} }}),
  }});
  await fetchSingleEwbRowWeb(1);
  assert.strictEqual(activeItem.data['orgrefcode'], 'OCR_ORIGIN');
  assert.strictEqual(activeItem.data['Origen'], 'OCR_ORIGIN');
  assert.strictEqual(activeItem.data['Vehicle No *'], 'OCR_VEH');
  assert.strictEqual(activeItem.data['PickupPoint'], 'MANUAL_PICKUP');
  assert.strictEqual(activeItem.data['destrefcode'], 'Rajpura');
  assert.strictEqual(activeItem.data['DeliveryPoint'], 'Rajpura');
  assert(!activeItem.ewaybill_enrichment.updated_fields.includes('orgrefcode'));
  assert(!activeItem.ewaybill_enrichment.updated_fields.includes('Vehicle No *'));
  assert(!activeItem.ewaybill_enrichment.updated_fields.includes('PickupPoint'));
  assert(activeItem.ewaybill_enrichment.updated_fields.includes('destrefcode'));
  assert(activeItem.ewaybill_enrichment.updated_fields.includes('DeliveryPoint'));
  assert.strictEqual(getBnfFieldValue(activeItem.data, 'Origen'), 'OCR_ORIGIN');
  assert.strictEqual(getBnfFieldValue(activeItem.data, 'PickupPoint'), 'MANUAL_PICKUP');
  assert.strictEqual(getBnfFieldValue(activeItem.data, 'VehicleNo'), 'OCR_VEH');
  assert.strictEqual(getBnfFieldValue(activeItem.data, 'Destination'), 'Rajpura');

  // 4. User manually edits non-green field ('orgrefcode' after conflict) -> retrying row again NEVER overwrites it
  makeEl('edit_org', {{ value: 'POST_CONFLICT_MANUAL' }});
  handleEwbManualFieldChangeWeb('edit_org', 'POST_CONFLICT_MANUAL');
  activeItem.data['orgrefcode'] = 'POST_CONFLICT_MANUAL';
  assert(activeItem.ewaybill_manual_fields.includes('orgrefcode'));
  await fetchSingleEwbRowWeb(1);
  assert.strictEqual(activeItem.data['orgrefcode'], 'POST_CONFLICT_MANUAL');

  // 5. Empty OCR vehicle baseline ('') restores '' (not EWB1's truck) on conflict
  activeItem = JSON.parse(JSON.stringify({{
    id: 'repro-empty-veh',
    ocrEngine: 'surya_ocr',
    data: {json.dumps(empty_veh_data)},
    record: {json.dumps(empty_veh_data)},
    ewaybill_enrichment: {json.dumps(empty_veh_meta)},
    ewaybill_manual_fields: [],
  }}));
  verifiedBatch = [activeItem];
  await fetchSingleEwbRowWeb(1);
  assert.strictEqual(activeItem.data['Vehicle No *'], '');
  assert(!activeItem.ewaybill_enrichment.updated_fields.includes('Vehicle No *'));
  console.log('MULTI_EWB_RETRY_CONFLICT_OK');
}})();
"""
        tmp_js = os.path.join(self._tmp_dir.name, "retry_conflict_repro.js")
        with open(tmp_js, "w", encoding="utf-8") as fh:
            fh.write(retry_js)
        node_out = subprocess.run([node_path, tmp_js], capture_output=True, text=True)
        self.assertEqual(node_out.returncode, 0, node_out.stderr + node_out.stdout)
        self.assertIn("MULTI_EWB_RETRY_CONFLICT_OK", node_out.stdout)

        # Actual 58-column Excel workbook export from restored conflict data
        _, xls_conflict_bytes, _, _ = main._build_workbook_for_docs(
            [main.SingleDocumentExport(filename="conflict.pdf", document_title="Conflict", data=be_conflict_data)],
            format_type="gr_bnf_58",
            include_audit_meta=False,
        )
        ws_c = main.openpyxl.load_workbook(BytesIO(xls_conflict_bytes)).active
        hdrs_c = [ws_c.cell(1, c).value for c in range(1, ws_c.max_column + 1)]
        self.assertEqual(len(hdrs_c), 58)
        self.assertEqual(ws_c.cell(2, hdrs_c.index("Origen") + 1).value, "OCR_ORIGIN")
        self.assertEqual(ws_c.cell(2, hdrs_c.index("PickupPoint") + 1).value, "MANUAL_PICKUP")
        self.assertEqual(ws_c.cell(2, hdrs_c.index("Destination") + 1).value, "Rajpura")
        self.assertEqual(ws_c.cell(2, hdrs_c.index("DeliveryPoint") + 1).value, "Rajpura")
        self.assertEqual(ws_c.cell(2, hdrs_c.index("VehicleNo") + 1).value, "OCR_VEH")

    def test_web_location_and_vehicle_green_borders_mirror_and_manual_persistence(self):
        node_path = shutil.which("node")
        if not node_path:
            self.skipTest("node runtime unavailable")
        html_path = os.path.join(os.path.dirname(__file__), "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as fh:
            html_src = fh.read()

        def _slice_fn(start_marker: str, end_marker: str) -> str:
            s_idx = html_src.index(start_marker)
            e_idx = html_src.index(end_marker, s_idx)
            return html_src[s_idx:e_idx]

        # Extract authentic helper definitions from index.html directly
        bnf_fn = _slice_fn("function cleanKeyStr(s)", "// --- Application State ---")
        cfg_block = _slice_fn("const STEP2_INPUT_CONFIG = [", "const EWB_STATUS_META_WEB =")
        key_fn = _slice_fn("function getStep2FieldKeyByIdWeb(inputId)", "function normalizeEwbCompareValueWeb")
        alias_fn = _slice_fn("function syncSharedFieldAliasesWeb(dataObj, canonicalKey, val)", "async function fetchSingleEwbRowWeb(idx)")
        green_fn = _slice_fn("function getActiveEwbProtectedSetWeb()", "function renderEwaybillStatusWeb(rawMeta)")
        manual_fn = _slice_fn("function handleEwbManualFieldChangeWeb(inputId, newVal)", "async function refreshEwaybillDetailsWeb()")
        mirror_fn = _slice_fn("function bindMirrorDefaultWeb(sourceId, targetId)", "function attachStep2RealtimeValidation()")

        js_harness = f"""
const assert = require('assert');
let isPopulatingEditFormWeb = false;
const elements = new Map();
function makeEl(id, extra = {{}}) {{
  const classes = new Set();
  const listeners = {{}};
  const el = Object.assign({{
    id,
    value: '',
    dataset: {{}},
    classList: {{
      add: (...cs) => cs.forEach(c => classes.add(c)),
      remove: (...cs) => cs.forEach(c => classes.delete(c)),
      contains: c => classes.has(c),
    }},
    addEventListener: (ev, cb) => {{ (listeners[ev] = listeners[ev] || []).push(cb); }},
    dispatchEvent: (ev) => {{ (listeners[ev.type] || []).forEach(cb => cb(ev)); }},
  }}, extra);
  elements.set(id, el);
  return el;
}}
const document = {{ getElementById: id => elements.get(id) || null }};
function formatDdMmYyyyWeb(v) {{ return String(v || '').trim(); }}
function sanitizeEwbValidUptoWeb(v) {{ return String(v || '').trim(); }}
function normalizeEwbCompareValueWeb(val) {{ return String(val || '').trim().toUpperCase(); }}
let activeItem = {{
  id: 'lr1',
  data: {{
    'orgrefcode': 'Neemrana',
    'Origen': 'Neemrana',
    'destrefcode': 'Rajpura',
    'Destination': 'Rajpura',
    'PickupPoint': 'Neemrana',
    'DeliveryPoint': 'Rajpura',
    'Vehicle No *': 'NL01AF1465',
  }},
  ewaybill_enrichment: {{
    status: 'success',
    ewaybill_no: '751674273688',
    updated_fields: ['orgrefcode', 'destrefcode', 'PickupPoint', 'DeliveryPoint', 'Vehicle No *'],
    api_field_values: {{
      'orgrefcode': 'Neemrana',
      'destrefcode': 'Rajpura',
      'PickupPoint': 'Neemrana',
      'DeliveryPoint': 'Rajpura',
      'Vehicle No *': 'NL01AF1465',
    }},
  }},
  ewaybill_manual_fields: [],
}};
function renderEwaybillStatusWeb() {{}}
{bnf_fn}
{cfg_block}
{key_fn}
{alias_fn}
{green_fn}
{manual_fn}
{mirror_fn}

const orgEl = makeEl('edit_org', {{ value: 'Neemrana', dataset: {{ prevMirrorVal: 'Neemrana' }} }});
const destEl = makeEl('edit_dest', {{ value: 'Rajpura', dataset: {{ prevMirrorVal: 'Rajpura' }} }});
const pickEl = makeEl('edit_pickup_point', {{ value: 'Neemrana' }});
const delivEl = makeEl('edit_delivery_point', {{ value: 'Rajpura' }});
const vehEl = makeEl('edit_vehno', {{ value: 'NL01AF1465' }});
makeEl('edit_grdt', {{ value: '28-09-2026', dataset: {{ prevMirrorVal: '28-09-2026' }} }});
makeEl('edit_ewaybilldt', {{ value: '28-09-2026' }});
makeEl('ewaybillHighlightHint');

applyEwbHighlightsWeb();
assert(orgEl.classList.contains('border-emerald-500'));
assert(destEl.classList.contains('border-emerald-500'));
assert(pickEl.classList.contains('border-emerald-500'));
assert(delivEl.classList.contains('border-emerald-500'));
assert(vehEl.classList.contains('border-emerald-500'));

bindMirrorDefaultWeb('edit_org', 'edit_pickup_point');
// User manually edits Origin Station -> removes green border on BOTH Origin Station and mirrored Pickup Point
orgEl.value = 'JAIPUR';
handleEwbManualFieldChangeWeb('edit_org', 'JAIPUR');
orgEl.dispatchEvent({{ type: 'input' }});
assert(!orgEl.classList.contains('border-emerald-500'));
assert.strictEqual(pickEl.value, 'JAIPUR');
assert(!pickEl.classList.contains('border-emerald-500'));
assert(activeItem.ewaybill_manual_fields.includes('orgrefcode'));
assert(activeItem.ewaybill_manual_fields.includes('PickupPoint'));
assert(vehEl.classList.contains('border-emerald-500'));

// syncSharedFieldAliasesWeb updates canonical keys without injecting unnecessary legacy keys
const minimalObj = {{ 'orgrefcode': 'Neemrana', 'PickupPoint': 'Neemrana', 'Vehicle No *': 'NL01AF1465' }};
syncSharedFieldAliasesWeb(minimalObj, 'orgrefcode', 'JAIPUR');
syncSharedFieldAliasesWeb(minimalObj, 'PickupPoint', 'JAIPUR');
syncSharedFieldAliasesWeb(minimalObj, 'Vehicle No *', 'RJ32GE4379');
assert.strictEqual(minimalObj['Origen'], 'JAIPUR');
assert.strictEqual(minimalObj['vehno'], 'RJ32GE4379');
assert(!('from' in minimalObj) && !('origin' in minimalObj) && !('org' in minimalObj));
assert(!('pickup_point' in minimalObj) && !('pickuppoint' in minimalObj));
assert(!('Vehicle No' in minimalObj) && !('vehicle_no' in minimalObj));

// Legacy object already containing optional alias DOES update it
const legacyObj = {{ 'PickupPoint': 'Neemrana', 'pickup_point': 'Neemrana' }};
syncSharedFieldAliasesWeb(legacyObj, 'PickupPoint', 'JAIPUR');
assert.strictEqual(legacyObj['pickup_point'], 'JAIPUR');

// getBnfFieldValue prefers canonical orgrefcode/destrefcode/PickupPoint/DeliveryPoint/Vehicle No * over stale aliases and strips state codes
const staleWebRecord = {{
  'orgrefcode': 'NEEMRANA-(RJ)',
  'Origen': 'STALE_ORG',
  'from': 'STALE_FROM',
  'destrefcode': 'RAJPURA - (PB)',
  'Destination': 'STALE_DEST',
  'to': 'STALE_TO',
  'PickupPoint': 'NEEMRANA-(RJ)',
  'pickup_point': 'STALE_PP',
  'pickuppoint': 'STALE_PP2',
  'DeliveryPoint': 'RAJPURA - (PB)',
  'delivery_point': 'STALE_DP',
  'Vehicle No *': 'NL01AF1465',
  'Vehicle No': 'STALE_VEH',
  'ftl': 'FTL',
}};
assert.strictEqual(getBnfFieldValue(staleWebRecord, 'Origen'), 'NEEMRANA');
assert.strictEqual(getBnfFieldValue(staleWebRecord, 'Destination'), 'RAJPURA');
assert.strictEqual(getBnfFieldValue(staleWebRecord, 'PickupPoint'), 'NEEMRANA');
assert.strictEqual(getBnfFieldValue(staleWebRecord, 'DeliveryPoint'), 'RAJPURA');
assert.strictEqual(getBnfFieldValue(staleWebRecord, 'VehicleNo'), 'NL01AF1465');
assert.strictEqual(getBnfFieldValue(staleWebRecord, 'FTL'), 'F');
console.log('WEB_LOCATION_VEHICLE_OK');
"""
        tmp_js = os.path.join(self._tmp_dir.name, "web_loc_veh_test.js")
        with open(tmp_js, "w", encoding="utf-8") as fh:
            fh.write(js_harness)
        node_run = subprocess.run([node_path, tmp_js], capture_output=True, text=True)
        self.assertEqual(node_run.returncode, 0, node_run.stderr + node_run.stdout)
        self.assertIn("WEB_LOCATION_VEHICLE_OK", node_run.stdout)


if __name__ == "__main__":
    unittest.main()
