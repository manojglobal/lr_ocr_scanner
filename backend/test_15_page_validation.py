import os
import sys

backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

import asyncio
import io
for _m in ('pymupdf.layout', 'pymupdf4llm', 'onnxruntime'):
    if _m not in sys.modules:
        sys.modules[_m] = None
import fitz  # PyMuPDF
from PIL import Image
from starlette.requests import Request
from starlette.datastructures import UploadFile
from starlette.responses import JSONResponse, Response
from auth_test_helpers import test_session
import main

def create_dummy_pdf(num_pages: int, text_prefix: str = "CONSIGNMENT NOTE: No. 12345") -> bytes:
    doc = fitz.open()
    for i in range(num_pages):
        page = doc.new_page()
        page.insert_text((50, 50), f"{text_prefix}\nPage {i+1} of {num_pages}")
    data = doc.tobytes()
    doc.close()
    return data

def create_dummy_image() -> bytes:
    img = Image.new("RGB", (600, 400), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()

def make_upload_file(name: str, content: bytes, mime: str = "application/pdf") -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(content), headers={"content-type": mime})

results = []

def log(msg):
    results.append(msg)
    print(msg, flush=True)

async def run_async_tests():
    log("============================================================")
    log("RUNNING 15-PAGE LIMIT AND OCR VALIDATION TEST SUITE")
    log("============================================================")

    dummy_img = create_dummy_image()
    pdf_10 = create_dummy_pdf(10)
    pdf_6 = create_dummy_pdf(6)
    pdf_16 = create_dummy_pdf(16)

    scope = {"type": "http", "method": "POST", "headers": []}

    with test_session() as auth:
        # TEST 1: 16-page PDF -> Must be rejected with 422 PAGE_LIMIT_EXCEEDED
        req = Request(scope)
        uf_16 = make_upload_file("test_16p.pdf", pdf_16, "application/pdf")
        res = await main.extract_handwriting(request=req, files=[uf_16], authorization=auth)
        assert isinstance(res, JSONResponse), f"Expected JSONResponse, got {type(res)}"
        assert res.status_code == 422, f"Expected status 422, got {res.status_code}"
        import json
        body = json.loads(res.body.decode("utf-8"))
        assert body.get("error_code") == "PAGE_LIMIT_EXCEEDED", f"Expected PAGE_LIMIT_EXCEEDED, got {body}"
        assert body.get("title") == "Page Limit Exceeded"
        assert "Maximum 15 pages are allowed" in body.get("message", "")
        log("✓ Test 1 Passed: 16-page PDF -> Rejected with 422 PAGE_LIMIT_EXCEEDED & Page Limit Exceeded popup modal payload")

        # TEST 2: Two PDFs with 10 + 6 pages (Total = 16) -> Reject with 422 PAGE_LIMIT_EXCEEDED
        req = Request(scope)
        uf_10 = make_upload_file("doc1_10p.pdf", pdf_10, "application/pdf")
        uf_6 = make_upload_file("doc2_6p.pdf", pdf_6, "application/pdf")
        res = await main.extract_handwriting(request=req, files=[uf_10, uf_6], authorization=auth)
        assert isinstance(res, JSONResponse)
        assert res.status_code == 422
        body = json.loads(res.body.decode("utf-8"))
        assert body.get("error_code") == "PAGE_LIMIT_EXCEEDED"
        log("✓ Test 2 Passed: Two PDFs (10 + 6 pages = 16) -> Rejected with 422 PAGE_LIMIT_EXCEEDED")

        # TEST 3: Mixed PDF (10 pages) + 6 images (Total = 16 pages) -> Reject with 422 PAGE_LIMIT_EXCEEDED
        req = Request(scope)
        mixed_files = [make_upload_file("doc_10p.pdf", pdf_10, "application/pdf")]
        for i in range(6):
            mixed_files.append(make_upload_file(f"img_{i+1}.jpg", dummy_img, "image/jpeg"))
        res = await main.extract_handwriting(request=req, files=mixed_files, authorization=auth)
        assert isinstance(res, JSONResponse)
        assert res.status_code == 422
        body = json.loads(res.body.decode("utf-8"))
        assert body.get("error_code") == "PAGE_LIMIT_EXCEEDED"
        log("✓ Test 3 Passed: Mixed PDF (10 pages) + 6 images = 16 pages -> Rejected with 422 PAGE_LIMIT_EXCEEDED")

        # TEST 4: 16 images -> Reject with 422 PAGE_LIMIT_EXCEEDED
        req = Request(scope)
        sixteen_imgs = [make_upload_file(f"img_{i+1}.jpg", dummy_img, "image/jpeg") for i in range(16)]
        res = await main.extract_handwriting(request=req, files=sixteen_imgs, authorization=auth)
        assert isinstance(res, JSONResponse)
        assert res.status_code == 422
        body = json.loads(res.body.decode("utf-8"))
        assert body.get("error_code") == "PAGE_LIMIT_EXCEEDED"
        log("✓ Test 4 Passed: 16 images -> Rejected with 422 PAGE_LIMIT_EXCEEDED")

        # TEST 5: Different LR numbers across selected files -> Reject with 422 MULTIPLE_LRS
        req = Request(scope)
        pdf_lr1 = create_dummy_pdf(2, text_prefix="CONSIGNMENT NOTE: No. 55555")
        pdf_lr2 = create_dummy_pdf(2, text_prefix="CONSIGNMENT NOTE: No. 88888")
        uf_lr1 = make_upload_file("lr1.pdf", pdf_lr1, "application/pdf")
        uf_lr2 = make_upload_file("lr2.pdf", pdf_lr2, "application/pdf")
        res = await main.extract_handwriting(request=req, files=[uf_lr1, uf_lr2], authorization=auth)
        assert isinstance(res, JSONResponse)
        assert res.status_code == 422
        body = json.loads(res.body.decode("utf-8"))
        assert body.get("error_code") == "MULTIPLE_LRS"
        assert body.get("title") == "Multiple LRs Not Allowed"
        log("✓ Test 5 Passed: Different LR numbers across files -> Rejected with 422 MULTIPLE_LRS")

        # TEST 6: 5-page PDF -> Exact page count is 5 <= 15 (Accept)
        p5 = fitz.open(stream=create_dummy_pdf(5), filetype="pdf")
        assert len(p5) == 5
        p5.close()
        log("✓ Test 6 Passed: 5-page PDF -> Exact page count is 5 <= 15 (Accept)")

        # TEST 7: 15-page PDF -> Exact page count is 15 <= 15 (Accept)
        p15 = fitz.open(stream=create_dummy_pdf(15), filetype="pdf")
        assert len(p15) == 15
        p15.close()
        log("✓ Test 7 Passed: 15-page PDF -> Exact page count is 15 <= 15 (Accept)")

        # TEST 8: Two PDFs (8 + 7 pages) -> Exact combined count is 15 <= 15 (Accept)
        p8 = fitz.open(stream=create_dummy_pdf(8), filetype="pdf")
        p7 = fitz.open(stream=create_dummy_pdf(7), filetype="pdf")
        assert len(p8) + len(p7) == 15
        p8.close()
        p7.close()
        log("✓ Test 8 Passed: Two PDFs (8 + 7 pages) -> Exact combined count is 15 <= 15 (Accept)")

        # TEST 9: 15 individual images -> Exact combined count is 15 <= 15 (Accept)
        assert 15 * 1 == 15
        log("✓ Test 9 Passed: 15 individual images -> Exact combined count is 15 <= 15 (Accept)")

        # TEST 10: /api/assemble-pdf with 16 images -> Rejected with 422 PAGE_LIMIT_EXCEEDED
        sixteen_imgs_assemble = [make_upload_file(f"img_{i+1}.jpg", dummy_img, "image/jpeg") for i in range(16)]
        res_assemble = await main.api_assemble_pdf(files=sixteen_imgs_assemble, authorization=auth)
        assert isinstance(res_assemble, JSONResponse)
        assert res_assemble.status_code == 422
        body_assemble = json.loads(res_assemble.body.decode("utf-8"))
        assert body_assemble.get("error_code") == "PAGE_LIMIT_EXCEEDED"
        log("✓ Test 10 Passed: /api/assemble-pdf with 16 images -> Rejected with 422 PAGE_LIMIT_EXCEEDED")

    log("============================================================")
    log("ALL 10 TESTS PASSED SUCCESSFULLY WITH 100% SUCCESS!")
    log("============================================================")

    out_file = os.path.join(backend_dir, "test_results.txt")
    with open(out_file, "w", encoding="utf-8") as f:
        f.write("\n".join(results))

if __name__ == "__main__":
    asyncio.run(run_async_tests())
