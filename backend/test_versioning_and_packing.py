import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")
for _m in ("pymupdf.layout", "pymupdf4llm", "onnxruntime"):
    sys.modules.setdefault(_m, None)

import main  # noqa: E402


class TestWebVersioningAndPermanentBoxPacking(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_01_index_html_injects_version_and_rewrites_static_assets(self):
        version_info = main._get_web_version_info()
        version = version_info["version"]
        multi_lr_hash = version_info["assets"]["multi_lr.js"]

        for route in ("/", "/web", "/static/index.html"):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers.get("x-app-version"), version)
            self.assertEqual(resp.headers.get("cache-control"), "no-cache")
            self.assertEqual(resp.headers.get("etag"), f'"{version}"')
            self.assertIn(f'/static/multi_lr.js?v={multi_lr_hash}', resp.text)
            self.assertIn(f'<meta name="app-version" content="{version}" />', resp.text)
            self.assertIn(f'window.__APP_VERSION__ = "{version}";', resp.text)
            self.assertIn('<meta http-equiv="Cache-Control" content="no-cache" />', resp.text)
            self.assertNotIn('http-equiv="Pragma"', resp.text)
            self.assertNotIn('http-equiv="Expires"', resp.text)
            self.assertNotIn("no-store", resp.headers.get("cache-control", ""))

            # Same version ETag -> 304 so browser reuses cached HTML
            not_mod = self.client.get(route, headers={"If-None-Match": f'"{version}"'})
            self.assertEqual(not_mod.status_code, 304)

            # Different version ETag -> 200 fresh HTML
            stale = self.client.get(route, headers={"If-None-Match": '"000000000000"'})
            self.assertEqual(stale.status_code, 200)

    def test_02_version_and_health_endpoints(self):
        v_resp = self.client.get("/api/version")
        self.assertEqual(v_resp.status_code, 200)
        data = v_resp.json()
        self.assertRegex(data["version"], r"^[0-9a-f]{12}$")
        self.assertIn("multi_lr.js", data["assets"])
        self.assertIn("no-store", v_resp.headers.get("cache-control", ""))

        h_resp = self.client.get("/api/health")
        self.assertEqual(h_resp.status_code, 200)
        self.assertEqual(h_resp.json().get("app_version"), data["version"])
        self.assertEqual(h_resp.headers.get("x-app-version"), data["version"])
        self.assertIn("X-App-Version", h_resp.headers.get("access-control-expose-headers", ""))

        c_resp = self.client.get("/api/config")
        self.assertEqual(c_resp.status_code, 200)
        self.assertEqual(c_resp.headers.get("x-app-version"), data["version"])

    def test_03_static_asset_cache_headers_etag_and_traversal(self):
        info = main._get_web_version_info()
        asset_hash = info["assets"]["multi_lr.js"]

        # Cache-Control: no-cache lets the browser store and revalidate via ETag
        ok_ver = self.client.get(f"/static/multi_lr.js?v={asset_hash}")
        self.assertEqual(ok_ver.status_code, 200)
        self.assertEqual(ok_ver.headers.get("cache-control"), "no-cache")
        self.assertIsNone(ok_ver.headers.get("pragma"))
        self.assertEqual(ok_ver.headers.get("etag"), f'"{asset_hash}"')
        self.assertEqual(ok_ver.headers.get("x-app-version"), info["version"])

        # Same version/ETag -> 304 Not Modified (browser reuses cached file)
        not_mod = self.client.get(
            f"/static/multi_lr.js?v={asset_hash}",
            headers={"If-None-Match": f'"{asset_hash}"'},
        )
        self.assertEqual(not_mod.status_code, 304)

        # Unversioned or changed ETag -> 200 with fresh file and no-cache
        unver = self.client.get("/static/multi_lr.js")
        self.assertEqual(unver.status_code, 200)
        self.assertEqual(unver.headers.get("cache-control"), "no-cache")

        stale = self.client.get(
            f"/static/multi_lr.js?v={asset_hash}",
            headers={"If-None-Match": '"000000000000"'},
        )
        self.assertEqual(stale.status_code, 200)
        self.assertEqual(stale.headers.get("cache-control"), "no-cache")

        # Traversal blocked
        trav = self.client.get("/static/..%2Fmain.py")
        self.assertEqual(trav.status_code, 404)

    def test_04_version_changes_automatically_when_asset_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            idx = Path(tmp) / "index.html"
            js = Path(tmp) / "app.js"
            idx.write_text('<html><head><script src="/static/app.js"></script></head><body></body></html>', encoding="utf-8")
            js.write_text("window.v = 1;", encoding="utf-8")

            with mock.patch.object(main, "STATIC_DIR", tmp):
                main._STATIC_HASH_CACHE.clear()
                v1 = main._get_web_version_info()
                html1 = main._inject_web_versioning(idx.read_text(encoding="utf-8"), v1)

                js.write_text("window.v = 2; // changed asset", encoding="utf-8")
                v2 = main._get_web_version_info()
                html2 = main._inject_web_versioning(idx.read_text(encoding="utf-8"), v2)

                self.assertNotEqual(v1["version"], v2["version"])
                self.assertNotEqual(v1["assets"]["app.js"], v2["assets"]["app.js"])
                self.assertIn(f'/static/app.js?v={v1["assets"]["app.js"]}', html1)
                self.assertIn(f'/static/app.js?v={v2["assets"]["app.js"]}', html2)

    def test_05_packing_permanently_box_in_canonicalize_map_and_xlsx(self):
        for raw in ("CTR", "Cartons", "BAG", "", None, "Frames"):
            payload = {
                "grno (*)": "32978",
                "grdt *": "30-12-2026",
                "packing": raw,
                "Packing": raw,
                "packaging": raw,
                "bookedpckgs": "120",
            }
            canon = main.canonicalize_extracted_data(dict(payload))
            self.assertEqual(canon["packing"], "Box")

            row_list = main.map_to_gr_row(dict(payload), main.LR_FORMAT_58_HEADERS)
            packing_idx = main.LR_FORMAT_58_HEADERS.index("Packing")
            pcs_idx = main.LR_FORMAT_58_HEADERS.index("PCS")
            self.assertEqual(row_list[packing_idx], "Box")
            self.assertEqual(str(row_list[pcs_idx]), "120")

        doc = main.SingleDocumentExport(
            filename="lr.pdf",
            data={
                "grno (*)": "32978",
                "grdt *": "30-12-2026",
                "packing": "CTR",
                "bookedpckgs": "45",
                "freight": "1000",
            },
        )
        _, xlsx_bytes, _, _ = main._build_workbook_for_docs(
            [doc], "gr_bnf_49", include_audit_meta=False, web_mode=True
        )
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        ws = wb["Sheet1"]
        headers = [c.value for c in ws[1]]
        packing_col = headers.index("Packing") + 1
        pcs_col = headers.index("PCS") + 1
        self.assertEqual(ws.cell(row=2, column=packing_col).value, "Box")
        self.assertEqual(str(ws.cell(row=2, column=pcs_col).value), "45")

    def test_06_web_index_packing_box_and_version_script_syntax(self):
        html = (BACKEND_DIR / "static" / "index.html").read_text(encoding="utf-8")
        self.assertRegex(html, r'id="edit_packing"[^>]*value="Box"[^>]*readonly')
        self.assertRegex(html, r"case 'Packing':\s*return 'Box';")
        self.assertIn("d['packing'] = 'Box';", html)
        self.assertIn("setVal('edit_packing', 'Box');", html)
        self.assertIn('id="appVersionBadge"', html)
        self.assertIn('id="appUpdateBanner"', html)
        self.assertIn("pageshow", html)
        self.assertIn("bnf_reloaded_for_version", html)
        self.assertIn("resp.headers.get('X-App-Version')", html)
        self.assertIn("isSafeToAutoReload", html)

        # Validate the newly added inline versioning script parses cleanly with Node
        scripts = re.findall(r"<script>\s*([\s\S]*?)\s*</script>", html)
        self.assertTrue(scripts)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tmp:
            tmp.write(scripts[-1])
            tmp_path = tmp.name
        try:
            chk = subprocess.run(["node", "--check", tmp_path], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, msg=chk.stderr)
        finally:
            os.remove(tmp_path)


if __name__ == "__main__":
    unittest.main()
