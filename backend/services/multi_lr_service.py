"""Isolated service for handling Multiple LRs in a Single PDF.

Design guarantees:
- Reuses existing OCR, validation, E-Way Bill enrichment, storage, and cloud sync.
- Zero extra Gemini calls for normal single-LR PDFs (invoked only after text-layer
  pre-check OR the existing first Gemini call confirms multiple distinct LRs).
- Preserves the original uploaded PDF untouched alongside the separated LR PDFs.
- Processes each detected LR sequentially (one by one) with per-LR failure isolation
  so successful LRs remain available even if one LR fails.
- Enforces no additional max-LR cap beyond the existing 15-page upload limit.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import io
import json
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Awaitable, Callable

import fitz
import google.generativeai as genai
from fastapi import UploadFile
from fastapi.responses import JSONResponse
from PIL import Image
from pydantic import BaseModel


_CURRENT_SPLIT_PAGES: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "multi_lr_current_split_pages",
    default=None,
)


def get_current_split_pages() -> dict[str, Any] | None:
    """Returns pre-rendered page buffers for the current multi-LR split task, if any."""
    return _CURRENT_SPLIT_PAGES.get()


class MultiLrGroupSchema(BaseModel):
    lr_number: str
    pages: list[int]


class MultiLrGroupingResponse(BaseModel):
    groups: list[MultiLrGroupSchema]


class PageTriageItem(BaseModel):
    page: str
    is_consignment_note: bool = False
    is_new_lr_start: bool = False
    is_ewaybill_page: bool = False
    lr_number: str = ""
    rotation_deg: str = "0"


class EwbPageExtractResponse(BaseModel):
    ewaybill_numbers: list[str] = []


class MultiLrTriageResponse(BaseModel):
    pages: list[PageTriageItem]


class _EmptyForm(dict):
    def getlist(self, _key: str) -> list[Any]:
        return []


class InternalSplitRequest:
    """Minimal Request proxy forwarding auth/disconnect info with an empty form.

    Lets multi-LR processing reuse the untouched single-LR endpoint handler for
    each split PDF without duplicating OCR, validation, EWB, or storage logic.
    """

    def __init__(self, source_request: Any):
        self._src = source_request
        self._empty_form = _EmptyForm()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._src, name)

    async def form(self) -> Any:
        return self._empty_form

    async def is_disconnected(self) -> bool:
        if hasattr(self._src, "is_disconnected"):
            return bool(await self._src.is_disconnected())
        return False


def is_single_pdf_upload(all_uploads: list[UploadFile], allow_multi_lr: bool) -> bool:
    """Returns True only when allow_multi_lr is opted in for a single PDF upload."""
    if not allow_multi_lr or len(all_uploads) != 1:
        return False
    uf = all_uploads[0]
    fname = (uf.filename or "").strip().lower()
    ctype = (uf.content_type or "").strip().lower()
    return fname.endswith(".pdf") or ctype == "application/pdf"


def split_pdf_bytes_by_pages(pdf_bytes: bytes, page_indices_0based: list[int]) -> bytes:
    """Extracts the specified 0-based page indices from a PDF into a new PDF."""
    src_doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    out_doc = fitz.open()
    try:
        max_idx = len(src_doc)
        for p_idx in page_indices_0based:
            if 0 <= p_idx < max_idx:
                out_doc.insert_pdf(src_doc, from_page=p_idx, to_page=p_idx)
        if len(out_doc) == 0:
            raise ValueError("No valid pages selected for split PDF.")
        return out_doc.tobytes()
    finally:
        out_doc.close()
        src_doc.close()


def render_pdf_preview_bytes_sync(pdf_bytes: bytes, dpi: int = 120) -> tuple[list[bytes], list[str], list[str]]:
    """Renders all PDF pages to JPEG preview bytes and extracts text hints & labels."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    previews: list[bytes] = []
    texts: list[str] = []
    labels: list[str] = []
    try:
        for p_idx, page in enumerate(doc):
            texts.append(page.get_text() or "")
            pix = page.get_pixmap(dpi=dpi)
            previews.append(pix.tobytes("jpeg", jpg_quality=85))
            labels.append(f"Page {p_idx + 1}")
        return previews, texts, labels
    finally:
        doc.close()


def downscale_preview_bytes_sync(
    preview_bytes_list: list[bytes],
    scale: float = 0.64,
    quality: int = 82,
) -> list[bytes]:
    """Downscales already-rendered JPEG page previews without re-opening or re-rendering the PDF."""
    if not preview_bytes_list:
        return []
    safe_scale = max(0.2, min(1.0, float(scale)))
    out: list[bytes] = []
    for img_bytes in preview_bytes_list:
        try:
            with Image.open(io.BytesIO(img_bytes)) as im:
                rgb = im.convert("RGB") if im.mode != "RGB" else im
                new_w = max(1, int(round(rgb.width * safe_scale)))
                new_h = max(1, int(round(rgb.height * safe_scale)))
                resized = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                resized.save(buf, format="JPEG", quality=quality)
                out.append(buf.getvalue())
        except Exception:
            out.append(img_bytes)
    return out


def try_group_from_page_lr_entries(
    page_lr_entries: list[dict[str, Any]] | None,
    n_pages: int,
    normalize_lr_fn: Callable[[str], str],
    clean_grno_fn: Callable[[str], str],
) -> list[dict[str, Any]]:
    """Zero-extra-call grouping fast path when EVERY page is already assigned an LR number."""
    if not isinstance(page_lr_entries, list) or len(page_lr_entries) != n_pages or n_pages < 2:
        return []

    by_lr: dict[str, dict[str, Any]] = {}
    groups: list[dict[str, Any]] = []
    for idx, entry in enumerate(page_lr_entries):
        if not isinstance(entry, dict) or not entry.get("is_consignment_note"):
            # Unassigned supporting page (invoice / EWB / back page) -> need Gemini grouping
            return []
        raw_lr = str(entry.get("lr_number") or "").strip()
        norm_lr = normalize_lr_fn(clean_grno_fn(raw_lr)) if raw_lr else ""
        if not norm_lr or norm_lr == "0" or len(norm_lr) < 2:
            return []
        if norm_lr in by_lr:
            by_lr[norm_lr]["page_indices"].append(idx)
        else:
            grp = {"lr_number": raw_lr, "page_indices": [idx]}
            by_lr[norm_lr] = grp
            groups.append(grp)

    if len(groups) < 2:
        return []
    for grp in groups:
        grp["page_indices"].sort()
    groups.sort(key=lambda g: g["page_indices"][0])
    return groups


def _strip_json_fences(raw_txt: str) -> str:
    txt = (raw_txt or "").strip()
    if txt.startswith("```json"):
        txt = txt[7:]
    if txt.startswith("```"):
        txt = txt[3:]
    if txt.endswith("```"):
        txt = txt[:-3]
    return txt.strip()


def _safe_parse_json(raw_txt: str) -> Any:
    """Parses JSON safely without crashing on runaway giant integer tokens."""
    return json.loads(
        _strip_json_fences(raw_txt),
        parse_int=lambda s: int(s) if len(s) <= 6 else -1,
    )


def _extract_page_index(raw_page: Any, n_pages: int) -> int | None:
    """Parses a 1-based page number from str/int safely into a 0-based index."""
    if isinstance(raw_page, bool) or raw_page is None:
        return None
    if isinstance(raw_page, int):
        p_num = raw_page
    else:
        m = re.fullmatch(r"\s*(?:page\s*)?(\d{1,3})\s*", str(raw_page), re.IGNORECASE)
        if not m:
            return None
        p_num = int(m.group(1))
    p_idx = p_num - 1
    return p_idx if 0 <= p_idx < n_pages else None


def _get_resp_diag(resp: Any) -> str:
    finish = "unknown"
    out_tok = None
    try:
        cands = getattr(resp, "candidates", None) or []
        if cands:
            finish = str(getattr(cands[0], "finish_reason", "unknown"))
    except Exception:
        pass
    try:
        um = getattr(resp, "usage_metadata", None)
        if um is not None:
            out_tok = getattr(um, "candidates_token_count", None)
    except Exception:
        pass
    return f"finish_reason={finish} output_tokens={out_tok}"


def triage_pdf_lr_groups_gemini(
    *,
    model: Any,
    thumbnail_bytes_list: list[bytes],
    page_labels: list[str] | None,
    page_texts: list[str] | None,
    safety_settings: Any,
    to_gemini_schema_fn: Callable[[Any], Any],
    normalize_lr_fn: Callable[[str], str],
    clean_grno_fn: Callable[[str], str],
) -> list[dict[str, Any]] | None:
    """Lightweight single-task multi-LR triage run BEFORE full OCR on multi-page PDFs.

    Returns:
      - list of >= 1 groups when triage succeeds deterministically.
      - None when triage fails or returns invalid output (caller falls back safely).
    """
    n_pages = len(thumbnail_bytes_list)
    if n_pages < 2:
        return None

    parts: list[Any] = [
        (
            "TASK: Classify each page of a logistics PDF to detect whether it contains "
            "one or MULTIPLE distinct LR / Consignment Note (Bilty) documents.\n"
            f"Total pages: {n_pages} (1-based: 1..{n_pages}).\n\n"
            "STRICT PAGE COMPLETENESS RULE:\n"
            f"- Return EXACTLY {n_pages} entries in `pages` — one entry for EACH page from '1' to '{n_pages}' in order.\n"
            "- Do NOT miss, skip, merge, duplicate, or invent extra page numbers (no pages beyond '" + str(n_pages) + "').\n"
            "- Carefully inspect EVERY page (including middle and final pages) so a 2nd/3rd LR is never missed.\n\n"
            "For EVERY page, return:\n"
            "- page: 1-based page number as a short numeric string (e.g. '1', '2', ..., up to '" + str(n_pages) + "').\n"
            "- is_consignment_note: true ONLY if this page is an LR / Bilty / Consignment Note / G.R. "
            "(false for Tax Invoices, E-Way Bills, packing lists, RC/DL/PAN, gate passes, blank/back pages).\n"
            "- is_new_lr_start: true if this page starts a NEW distinct LR / Consignment Note "
            "(even if Vehicle No, Seal No, Consignor, Date, and Route are identical — e.g. multi-point unloading, "
            "and even if the LR number is handwritten, faint, or unreadable). "
            "False for continuation/supporting pages or duplicate copies of the SAME LR number.\n"
            "- lr_number: exact LR / Bilty / GR / Consignment Note number shown on the page, or '' if absent/unreadable.\n"
            "Supporting pages (Tax Invoices, E-Way Bills) may appear BEFORE or AFTER their LR copy. "
            "Pages may be rotated 90 or 180 degrees. Read carefully."
        )
    ]

    for idx, p_bytes in enumerate(thumbnail_bytes_list):
        lbl = page_labels[idx] if (page_labels and idx < len(page_labels)) else f"Page {idx + 1}"
        snippet = ""
        if page_texts and idx < len(page_texts) and page_texts[idx]:
            txt_clean = re.sub(r"\s+", " ", str(page_texts[idx])).strip()[:220]
            if txt_clean:
                snippet = f" [Text hint: {txt_clean}]"
        parts.append(f"--- Page {idx + 1} ({lbl}) ---{snippet}")
        parts.append({"mime_type": "image/jpeg", "data": p_bytes})

    t_start = time.monotonic()
    try:
        resp = model.generate_content(
            parts,
            generation_config=genai.GenerationConfig(
                response_mime_type="application/json",
                response_schema=to_gemini_schema_fn(MultiLrTriageResponse),
                temperature=0.0,
                max_output_tokens=1024,
            ),
            safety_settings=safety_settings,
            request_options={"timeout": 20},
        )
        elapsed_s = time.monotonic() - t_start
        diag_str = _get_resp_diag(resp)
        if re.search(r"finish_reason=(?:2\b|.*MAX_TOKENS)", diag_str, re.IGNORECASE):
            print(f"[Multi-LR Triage] Truncated response (duration={elapsed_s:.2f}s {diag_str}); falling back.")
            return None
        parsed = _safe_parse_json(resp.text or "")
        raw_pages = parsed.get("pages") if isinstance(parsed, dict) else None
        if not isinstance(raw_pages, list) or not raw_pages:
            print(f"[Multi-LR Triage] Empty/invalid response (duration={elapsed_s:.2f}s {diag_str}); falling back.")
            return None
        if len(raw_pages) != n_pages:
            print(f"[Multi-LR Triage] Page count mismatch ({len(raw_pages)}/{n_pages}, duration={elapsed_s:.2f}s {diag_str}); falling back.")
            return None
        print(f"[Multi-LR Triage] OK duration={elapsed_s:.2f}s pages={len(raw_pages)}/{n_pages} {diag_str}")
    except Exception as exc:
        elapsed_s = time.monotonic() - t_start
        print(f"[Multi-LR Triage] Notice: triage failed (duration={elapsed_s:.2f}s), falling back to single-call path: {exc}")
        return None

    page_info: dict[int, dict[str, Any]] = {}
    for entry in raw_pages:
        if not isinstance(entry, dict):
            continue
        p_idx = _extract_page_index(entry.get("page"), n_pages)
        if p_idx is not None and p_idx not in page_info:
            page_info[p_idx] = entry

    if len(page_info) < n_pages:
        print(f"[Multi-LR Triage] Incomplete page coverage ({len(page_info)}/{n_pages}); falling back.")
        return None

    triage_summary = [
        (
            p + 1,
            int(bool((page_info.get(p) or {}).get("is_consignment_note", False))),
            int(bool((page_info.get(p) or {}).get("is_new_lr_start", False))),
            str((page_info.get(p) or {}).get("lr_number") or "").strip()[:16],
        )
        for p in range(n_pages)
    ]
    print(f"[Multi-LR Triage] Summary (page,is_cn,is_new,lr)={triage_summary}")

    groups_list: list[dict[str, Any]] = []
    by_norm_lr: dict[str, dict[str, Any]] = {}
    current_grp: dict[str, Any] | None = None
    leading_pages: list[int] = []

    for p_idx in range(n_pages):
        info = page_info.get(p_idx) or {}
        is_cn = bool(info.get("is_consignment_note", False))
        is_new_start = bool(info.get("is_new_lr_start", False))
        raw_lr = str(info.get("lr_number") or "").strip()
        norm_lr = normalize_lr_fn(clean_grno_fn(raw_lr)) if raw_lr else ""
        has_valid_lr = bool(norm_lr and norm_lr != "0" and len(norm_lr) >= 2)

        if is_cn and has_valid_lr and norm_lr in by_norm_lr:
            target = by_norm_lr[norm_lr]
            if leading_pages:
                target["page_indices"].extend(leading_pages)
                leading_pages.clear()
            target["page_indices"].append(p_idx)
            current_grp = target
            continue

        if is_cn and (is_new_start or current_grp is None or (has_valid_lr and by_norm_lr and norm_lr not in by_norm_lr)):
            init_pages = [*leading_pages, p_idx] if leading_pages else [p_idx]
            leading_pages.clear()
            new_grp: dict[str, Any] = {"lr_number": raw_lr, "page_indices": init_pages}
            groups_list.append(new_grp)
            if has_valid_lr:
                by_norm_lr[norm_lr] = new_grp
            current_grp = new_grp
            continue

        if current_grp is None:
            # Hold leading non-LR pages (cover / invoice / E-Way Bill before the first LR)
            # so they attach to the first real LR instead of forming a bogus split group.
            leading_pages.append(p_idx)
        else:
            current_grp["page_indices"].append(p_idx)
            if not current_grp["lr_number"] and is_cn and has_valid_lr:
                current_grp["lr_number"] = raw_lr
                by_norm_lr[norm_lr] = current_grp

    # If no consignment note was detected on any page, keep all pages in one group
    # so the caller falls back cleanly to normal single-LR handling/rejection.
    if not groups_list and leading_pages:
        groups_list.append({"lr_number": "", "page_indices": leading_pages})

    # Deduplicate and sort pages within each group and groups by first page
    for grp in groups_list:
        grp["page_indices"] = sorted(set(grp["page_indices"]))
    groups_list.sort(key=lambda item: item["page_indices"][0])
    return groups_list


def rotate_image_bytes_cw(img_bytes: bytes, cw_degrees: int, quality: int = 88) -> bytes:
    """Rotates JPEG bytes clockwise by 90/180/270 degrees (0 is a zero-cost no-op)."""
    if cw_degrees not in (90, 180, 270) or not img_bytes:
        return img_bytes
    transpose_map = {
        90: Image.Transpose.ROTATE_270,   # PIL rotates CCW; ROTATE_270 == 90° CW
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,   # ROTATE_90 == 270° CW (90° CCW)
    }
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            rgb = im.convert("RGB") if im.mode != "RGB" else im
            rotated = rgb.transpose(transpose_map[cw_degrees])
            buf = io.BytesIO()
            rotated.save(buf, format="JPEG", quality=quality)
            return buf.getvalue()
    except Exception:
        return img_bytes


def _parse_rotation_cw(raw_val: Any) -> int:
    m = re.fullmatch(r"\s*(0|90|180|270)\s*", str(raw_val or "0"))
    return int(m.group(1)) if m else 0


def extract_ewb_numbers_from_ewb_pages_gemini(
    *,
    model: Any,
    pdf_bytes: bytes | None,
    fallback_page_bytes: list[bytes] | None,
    ewb_page_indices_0based: list[int],
    rotations_by_page: dict[int, int] | None,
    safety_settings: Any,
    to_gemini_schema_fn: Callable[[Any], Any],
    dpi: int = 200,
) -> list[str]:
    """Reads 12-digit E-Way Bill number(s) STRICTLY from dedicated 'e-Way Bill System' page(s).

    LR and Invoice pages are never included in this request, so a handwritten/wrong EWB
    number on the LR page can never override the official printed E-Way Bill printout.
    """
    unique_idxs = sorted({int(i) for i in (ewb_page_indices_0based or []) if int(i) >= 0})
    if not unique_idxs:
        return []

    page_imgs: list[tuple[int, bytes]] = []
    if pdf_bytes:
        try:
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            try:
                for p_idx in unique_idxs:
                    if 0 <= p_idx < len(doc):
                        pix = doc[p_idx].get_pixmap(dpi=dpi)
                        img_b = pix.tobytes("jpeg", jpg_quality=92)
                        cw_deg = int((rotations_by_page or {}).get(p_idx, 0))
                        if cw_deg in (90, 180, 270):
                            img_b = rotate_image_bytes_cw(img_b, cw_deg, quality=92)
                        page_imgs.append((p_idx, img_b))
            finally:
                doc.close()
        except Exception:
            page_imgs = []

    if not page_imgs and fallback_page_bytes:
        for p_idx in unique_idxs:
            if 0 <= p_idx < len(fallback_page_bytes):
                page_imgs.append((p_idx, fallback_page_bytes[p_idx]))

    if not page_imgs:
        return []

    parts: list[Any] = [
        (
            "TASK: Read ONLY the official 12-digit GST E-Way Bill number(s) printed on these "
            "dedicated 'e-Way Bill System' page(s).\n"
            "- For a normal E-Way Bill: read ONLY the 12 digits beside 'E-Way Bill No:' (also shown under the barcode).\n"
            "- For a Consolidated E-Way Bill: IGNORE 'Consolidated E-Way Bill No.' in Section 1; "
            "read ONLY the 12-digit numbers from the 'E-WayBill No. & Date' column in Section 2 'Item Details'.\n"
            "- Read every digit carefully (do NOT confuse 8 vs 0 or 6 vs 5 or 3 vs 8).\n"
            "- Do NOT include dates, IRN, Ack No., GSTIN, Document No., or any non-12-digit number.\n"
            "- Return digits only (no spaces) inside `ewaybill_numbers`."
        )
    ]
    for p_idx, img_b in page_imgs:
        parts.append(f"--- E-Way Bill Page {p_idx + 1} ---")
        parts.append({"mime_type": "image/jpeg", "data": img_b})

    t_start = time.monotonic()
    try:
        resp = model.generate_content(
            parts,
            generation_config=genai.GenerationConfig(
                response_mime_type="application/json",
                response_schema=to_gemini_schema_fn(EwbPageExtractResponse),
                temperature=0.0,
                max_output_tokens=256,
            ),
            safety_settings=safety_settings,
            request_options={"timeout": 20},
        )
        parsed = _safe_parse_json(resp.text or "")
        raw_nums = parsed.get("ewaybill_numbers") if isinstance(parsed, dict) else None
        if not isinstance(raw_nums, list):
            return []
        cleaned: list[str] = []
        for item in raw_nums:
            digits = re.sub(r"\s+", "", str(item or ""))
            if re.fullmatch(r"\d{12}", digits) and digits not in cleaned:
                cleaned.append(digits)
        print(
            f"[EWB Page Only] Extracted {cleaned} from page(s) {[p + 1 for p, _ in page_imgs]} "
            f"in {time.monotonic() - t_start:.2f}s"
        )
        return cleaned
    except Exception as exc:
        print(f"[EWB Page Only] Notice: dedicated read failed ({time.monotonic() - t_start:.2f}s): {exc}")
        return []


def triage_pdf_chunks_parallel_gemini(
    *,
    model: Any,
    thumbnail_bytes_list: list[bytes],
    page_labels: list[str] | None,
    page_texts: list[str] | None,
    safety_settings: Any,
    to_gemini_schema_fn: Callable[[Any], Any],
    normalize_lr_fn: Callable[[str], str],
    clean_grno_fn: Callable[[str], str],
    chunk_size: int = 3,
    max_workers: int = 5,
    rotations_out: dict[int, int] | None = None,
    ewb_pages_out: set[int] | None = None,
) -> list[dict[str, Any]] | None:
    """Classifies a multi-page PDF in parallel 3-page chunks and groups deterministically.

    For a 6-page PDF, runs 2 parallel calls: Pages [1, 2, 3] and Pages [4, 5, 6].
    """
    n_pages = len(thumbnail_bytes_list)
    if n_pages < 2:
        return None

    size = max(1, int(chunk_size))
    chunks = [list(range(start, min(start + size, n_pages))) for start in range(0, n_pages, size)]
    base_schema = to_gemini_schema_fn(MultiLrTriageResponse)

    def _build_chunk_schema(chunk_indices: list[int]) -> Any:
        if not isinstance(base_schema, dict):
            return base_schema
        chunk_schema = copy.deepcopy(base_schema)
        chunk_schema["required"] = ["pages"]
        pages_node = (chunk_schema.get("properties") or {}).get("pages")
        if isinstance(pages_node, dict):
            pages_node["min_items"] = len(chunk_indices)
            pages_node["max_items"] = len(chunk_indices)
            item_node = pages_node.get("items")
            item_props = item_node.get("properties") if isinstance(item_node, dict) else None
            if isinstance(item_node, dict) and isinstance(item_props, dict):
                item_node["required"] = [
                    k
                    for k in (
                        "page",
                        "is_consignment_note",
                        "is_new_lr_start",
                        "is_ewaybill_page",
                        "lr_number",
                        "rotation_deg",
                    )
                    if k in item_props
                ]
                if isinstance(item_props.get("page"), dict):
                    item_props["page"]["enum"] = [str(i + 1) for i in chunk_indices]
                if isinstance(item_props.get("rotation_deg"), dict):
                    item_props["rotation_deg"]["enum"] = ["0", "90", "180", "270"]
        return chunk_schema

    def _classify_chunk(chunk_indices: list[int]) -> tuple[list[int], dict[int, dict[str, Any]] | None, str]:
        page_count = len(chunk_indices)
        page_nums_str = ", ".join(str(i + 1) for i in chunk_indices)
        gen_cfg = genai.GenerationConfig(
            response_mime_type="application/json",
            response_schema=_build_chunk_schema(chunk_indices),
            temperature=0.0,
            max_output_tokens=1024,
        )
        mapping_lines = "\n".join(
            f"- IMAGE {local_pos} of {page_count} -> page=\"{p_idx + 1}\""
            for local_pos, p_idx in enumerate(chunk_indices, start=1)
        )
        parts: list[Any] = [
            (
                f"TASK: Classify ONLY these {page_count} page image(s) from a logistics PDF: [{page_nums_str}].\n"
                "IMAGE-TO-PAGE MAPPING (1-to-1, in exact order):\n"
                f"{mapping_lines}\n\n"
                "STRICT OUTPUT RULES:\n"
                f"- Output EXACTLY {page_count} objects in `pages`, one per IMAGE above, in ascending order [{page_nums_str}].\n"
                "- NEVER skip a page, NEVER repeat a page number, NEVER output a page outside [" + page_nums_str + "].\n"
                "- Even if a page is rotated, faint, blank, or a duplicate copy, it still gets EXACTLY 1 object.\n\n"
                "FIELD RULES FOR EACH PAGE:\n"
                "- page: exact page string from [" + page_nums_str + "] matching the IMAGE label.\n"
                "- is_consignment_note: true ONLY if this page is an LR / Bilty / Consignment Note / G.R. "
                "(look for headers like 'CONSIGNMENT NOTE', 'LORRY RECEIPT', 'BILTY', 'G.R.', or Consignor/Consignee/Freight table). "
                "MUST be false for Tax Invoices, GST E-Way Bills, packing lists, RC/DL/PAN, gate passes, and blank/back pages.\n"
                "- is_new_lr_start: true ONLY when is_consignment_note=true AND this page begins a distinct LR / Consignment Note "
                "(true even if Vehicle No., Seal No., Consignor, Date, and Route are identical — e.g. multi-point unloading — "
                "and even if the LR number is handwritten or faint). MUST be false for non-LR pages or another copy of the SAME LR number.\n"
                "- is_ewaybill_page: true ONLY if this page is a dedicated GST E-Way Bill printout "
                "(header 'e-Way Bill System', 'Form GST EWB-01', 'Consolidated E-Way Bill', or barcode with 'E-Way Bill No:'). "
                "MUST be false for LR pages or Tax Invoices that merely mention an E-Way Bill number in text.\n"
                "- lr_number: exact LR / Bilty / G.R. number from the Consignment Note No. / LR No. box ONLY, "
                "or '' if is_consignment_note=false or unreadable. "
                "NEVER copy Invoice No., E-Way Bill No., Seal No., GSTIN, or Vehicle No. into lr_number.\n"
                "- rotation_deg: clockwise degrees needed to turn THIS image UPRIGHT so printed text reads horizontally left-to-right:\n"
                "  * '0' = already upright (normal reading).\n"
                "  * '90' = rotated left (top edge points LEFT; left-side header reads bottom-to-top) -> turn 90° clockwise.\n"
                "  * '180' = upside down -> turn 180°.\n"
                "  * '270' = rotated right (top edge points RIGHT; right-side header reads top-to-bottom) -> turn 90° counter-clockwise (270° clockwise)."
            )
        ]
        for local_pos, p_idx in enumerate(chunk_indices, start=1):
            lbl = page_labels[p_idx] if (page_labels and p_idx < len(page_labels)) else f"Page {p_idx + 1}"
            snippet = ""
            if page_texts and p_idx < len(page_texts) and page_texts[p_idx]:
                txt_clean = re.sub(r"\s+", " ", str(page_texts[p_idx])).strip()[:220]
                if txt_clean:
                    snippet = f" [Text hint: {txt_clean}]"
            parts.append(f"--- IMAGE {local_pos}/{page_count} = Page {p_idx + 1} ({lbl}) ---{snippet}")
            parts.append({"mime_type": "image/jpeg", "data": thumbnail_bytes_list[p_idx]})

        try:
            resp = model.generate_content(
                parts,
                generation_config=gen_cfg,
                safety_settings=safety_settings,
                request_options={"timeout": 20},
            )
            diag_str = _get_resp_diag(resp)
            if re.search(r"finish_reason=(?:2\b|.*MAX_TOKENS)", diag_str, re.IGNORECASE):
                return chunk_indices, None, f"MAX_TOKENS ({diag_str})"
            parsed = _safe_parse_json(resp.text or "")
            raw_pages = parsed.get("pages") if isinstance(parsed, dict) else None
            if not isinstance(raw_pages, list) or len(raw_pages) != len(chunk_indices):
                got_len = len(raw_pages) if isinstance(raw_pages, list) else "invalid"
                got_pages = (
                    [str(e.get("page")) if isinstance(e, dict) else type(e).__name__ for e in raw_pages][:12]
                    if isinstance(raw_pages, list)
                    else []
                )
                return chunk_indices, None, f"page_count={got_len}/{len(chunk_indices)} got_pages={got_pages} ({diag_str})"

            chunk_map: dict[int, dict[str, Any]] = {}
            expected_set = set(chunk_indices)
            for entry in raw_pages:
                if not isinstance(entry, dict):
                    continue
                p_idx = _extract_page_index(entry.get("page"), n_pages)
                if p_idx is not None and p_idx in expected_set and p_idx not in chunk_map:
                    chunk_map[p_idx] = entry
            if len(chunk_map) != len(chunk_indices):
                got_pages = [str(e.get("page")) if isinstance(e, dict) else type(e).__name__ for e in raw_pages][:12]
                return chunk_indices, None, f"coverage={len(chunk_map)}/{len(chunk_indices)} got_pages={got_pages} ({diag_str})"
            return chunk_indices, chunk_map, diag_str
        except Exception as exc:
            return chunk_indices, None, str(exc)

    t_start = time.monotonic()
    page_info: dict[int, dict[str, Any]] = {}
    workers = max(1, min(len(chunks), int(max_workers)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for c_idxs, c_map, diag in pool.map(_classify_chunk, chunks):
            human_chunk = [i + 1 for i in c_idxs]
            if c_map is None:
                elapsed_s = time.monotonic() - t_start
                print(
                    f"[Multi-LR Triage] Chunk {human_chunk} failed "
                    f"(duration={elapsed_s:.2f}s): {diag}; falling back."
                )
                return None
            page_info.update(c_map)

    elapsed_s = time.monotonic() - t_start
    if rotations_out is not None:
        for p in range(n_pages):
            deg = _parse_rotation_cw(page_info[p].get("rotation_deg"))
            if deg in (90, 180, 270):
                rotations_out[p] = deg
    if ewb_pages_out is not None:
        for p in range(n_pages):
            if bool(page_info[p].get("is_ewaybill_page", False)):
                ewb_pages_out.add(p)
    summary = [
        (
            p + 1,
            int(bool(page_info[p].get("is_consignment_note", False))),
            int(bool(page_info[p].get("is_new_lr_start", False))),
            str(page_info[p].get("lr_number") or "").strip()[:16],
            _parse_rotation_cw(page_info[p].get("rotation_deg")),
        )
        for p in range(n_pages)
    ]
    print(
        f"[Multi-LR Triage] Parallel chunks OK duration={elapsed_s:.2f}s "
        f"chunks={len(chunks)} (size={size}) pages={n_pages}/{n_pages} summary={summary}"
    )

    groups_list: list[dict[str, Any]] = []
    by_norm_lr: dict[str, dict[str, Any]] = {}
    current_grp: dict[str, Any] | None = None
    leading_pages: list[int] = []
    seen_supporting_since_cn = False

    for p_idx in range(n_pages):
        info = page_info[p_idx]
        is_cn = bool(info.get("is_consignment_note", False))
        is_new_start = bool(info.get("is_new_lr_start", False))
        raw_lr = str(info.get("lr_number") or "").strip()
        norm_lr = normalize_lr_fn(clean_grno_fn(raw_lr)) if raw_lr else ""
        has_valid_lr = bool(norm_lr and norm_lr != "0" and len(norm_lr) >= 2)

        if is_cn:
            if has_valid_lr and norm_lr in by_norm_lr:
                target = by_norm_lr[norm_lr]
                if leading_pages:
                    target["page_indices"].extend(leading_pages)
                    leading_pages.clear()
                target["page_indices"].append(p_idx)
                current_grp = target
                seen_supporting_since_cn = False
                continue

            starts_new_group = (
                is_new_start
                or current_grp is None
                or (has_valid_lr and by_norm_lr and norm_lr not in by_norm_lr)
                or (has_valid_lr and bool(current_grp["lr_number"]) and norm_lr != normalize_lr_fn(clean_grno_fn(current_grp["lr_number"])))
                or (not has_valid_lr and seen_supporting_since_cn)
            )
            if starts_new_group:
                init_pages = [*leading_pages, p_idx] if leading_pages else [p_idx]
                leading_pages.clear()
                new_grp: dict[str, Any] = {"lr_number": raw_lr if has_valid_lr else "", "page_indices": init_pages}
                groups_list.append(new_grp)
                if has_valid_lr:
                    by_norm_lr[norm_lr] = new_grp
                current_grp = new_grp
            else:
                current_grp["page_indices"].append(p_idx)
                if not current_grp["lr_number"] and has_valid_lr:
                    current_grp["lr_number"] = raw_lr
                    by_norm_lr[norm_lr] = current_grp
            seen_supporting_since_cn = False
        else:
            if current_grp is None:
                leading_pages.append(p_idx)
            else:
                current_grp["page_indices"].append(p_idx)
                seen_supporting_since_cn = True

    if not groups_list and leading_pages:
        groups_list.append({"lr_number": "", "page_indices": leading_pages})

    for grp in groups_list:
        grp["page_indices"] = sorted(set(grp["page_indices"]))
    groups_list.sort(key=lambda item: item["page_indices"][0])
    return groups_list


def detect_lr_page_groups_gemini(
    *,
    model: Any,
    preview_bytes_list: list[bytes],
    page_labels: list[str] | None,
    page_texts: list[str] | None,
    safety_settings: Any,
    to_gemini_schema_fn: Callable[[Any], Any],
    normalize_lr_fn: Callable[[str], str],
    clean_grno_fn: Callable[[str], str],
) -> list[dict[str, Any]]:
    """Groups a confirmed multi-LR PDF's pages by distinct LR using Gemini.

    Only called when multiple LRs are already confirmed (text layer or first OCR call)
    and supporting pages (invoices/E-Way Bills) need to be assigned to their parent LR.
    """
    n_pages = len(preview_bytes_list)
    if n_pages < 2:
        return []

    parts: list[Any] = [
        (
            "You are inspecting a multi-page logistics PDF containing MULTIPLE distinct "
            "LR / Consignment Note (Bilty) documents, each possibly followed by supporting pages "
            "(Tax Invoices, E-Way Bills, packing lists, gate passes, delivery receipts, or back pages).\n"
            f"Total pages: {n_pages} (numbered 1 to {n_pages}).\n\n"
            "Rules:\n"
            "1. Pages may be rotated 90 or 180 degrees; read rotated pages carefully to find LR/Bilty/GR No, "
            "Invoice No, and E-Way Bill No.\n"
            "2. Identify each distinct LR / Consignment Note by its LR / Bilty / GR / Consignment number "
            "(even if multiple LRs share the same Vehicle No, Seal No, Consignor, Date, and Route — "
            "e.g. multi-point unloading).\n"
            "3. Group EVERY page belonging to the same LR together (LR copy + its matching invoices, "
            "E-Way Bills, packing lists, back pages, etc., matching by LR No, Invoice No, E-Way Bill No, "
            "and page sequence).\n"
            "4. Never put the same page in two different groups.\n"
            f"5. Do NOT miss, skip, or omit ANY page — every single page from 1 to {n_pages} MUST appear in exactly one group.\n"
            "6. Never create a separate LR group for a standalone invoice/E-Way Bill that belongs to an LR.\n"
            "7. If all pages actually belong to a single LR, return 1 group with all pages.\n"
            "8. Use 1-based page numbers."
        )
    ]

    for idx, p_bytes in enumerate(preview_bytes_list):
        lbl = page_labels[idx] if (page_labels and idx < len(page_labels)) else f"Page {idx + 1}"
        snippet = ""
        if page_texts and idx < len(page_texts) and page_texts[idx]:
            txt_clean = re.sub(r"\s+", " ", str(page_texts[idx])).strip()[:260]
            if txt_clean:
                snippet = f" [Text hint: {txt_clean}]"
        parts.append(f"--- Page {idx + 1} ({lbl}) ---{snippet}")
        parts.append({"mime_type": "image/jpeg", "data": p_bytes})

    t_start = time.monotonic()
    try:
        resp = model.generate_content(
            parts,
            generation_config=genai.GenerationConfig(
                response_mime_type="application/json",
                response_schema=to_gemini_schema_fn(MultiLrGroupingResponse),
                temperature=0.0,
                max_output_tokens=1024,
            ),
            safety_settings=safety_settings,
            request_options={"timeout": 25},
        )
        parsed = _safe_parse_json(resp.text or "")
        raw_groups = parsed.get("groups") if isinstance(parsed, dict) else None
        if not isinstance(raw_groups, list):
            return []
        print(f"[Multi-LR Grouping] OK duration={time.monotonic() - t_start:.2f}s groups={len(raw_groups)} {_get_resp_diag(resp)}")
    except Exception as exc:
        print(f"[Multi-LR Grouping] Notice: grouping failed (duration={time.monotonic() - t_start:.2f}s): {exc}")
        return []

    merged_by_lr: dict[str, dict[str, Any]] = {}
    groups_list: list[dict[str, Any]] = []
    assigned_pages: set[int] = set()

    for g in raw_groups:
        if not isinstance(g, dict):
            continue
        raw_lr = str(g.get("lr_number") or "").strip()
        raw_pages = g.get("pages")
        if not isinstance(raw_pages, list):
            continue
        valid_pages: list[int] = []
        for p in raw_pages:
            try:
                p_idx = int(p) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= p_idx < n_pages and p_idx not in assigned_pages:
                valid_pages.append(p_idx)
                assigned_pages.add(p_idx)
        if not valid_pages:
            continue
        valid_pages.sort()

        norm_lr = normalize_lr_fn(clean_grno_fn(raw_lr)) if raw_lr else ""
        if norm_lr and norm_lr != "0" and len(norm_lr) >= 2 and norm_lr in merged_by_lr:
            merged_by_lr[norm_lr]["page_indices"] = sorted(
                set(merged_by_lr[norm_lr]["page_indices"]) | set(valid_pages)
            )
            continue

        entry = {"lr_number": raw_lr, "page_indices": valid_pages}
        groups_list.append(entry)
        if norm_lr and norm_lr != "0" and len(norm_lr) >= 2:
            merged_by_lr[norm_lr] = entry

    if not groups_list:
        return []

    groups_list.sort(key=lambda item: item["page_indices"][0])

    # Attach any omitted orphan pages to the preceding group (or group 0)
    for orphan in range(n_pages):
        if orphan in assigned_pages:
            continue
        target_grp = groups_list[0]
        for cand_grp in groups_list:
            if cand_grp["page_indices"][0] < orphan:
                target_grp = cand_grp
            else:
                break
        target_grp["page_indices"].append(orphan)
        target_grp["page_indices"].sort()
        assigned_pages.add(orphan)

    return groups_list


def _save_original_pdf_sync(
    *,
    raw_pdf_bytes: bytes,
    original_filename: str,
    batch_id: str,
    actor: dict[str, Any],
    total_pages: int,
    audit_snapshot_mod: Any,
    file_lifecycle_mod: Any,
) -> tuple[str, str]:
    """Saves the original untouched multi-LR PDF and registers owner metadata."""
    actor_user_id = str(actor.get("user_id") or "").strip()
    actor_user_mobile = str(actor.get("user_mobile") or "").strip()
    actor_user_name = str(actor.get("user_name") or "").strip()
    if not actor_user_id and not actor_user_mobile:
        raise RuntimeError("Cannot register original multi-LR PDF without authenticated owner identity.")

    base_name = os.path.basename(original_filename or "multi_lr.pdf")
    stem, ext = os.path.splitext(base_name)
    if not ext or ext.lower() != ".pdf":
        ext = ".pdf"
    clean_stem = re.sub(r"[^a-zA-Z0-9_\-\.]", "_", stem)[:35]
    saved_filename, saved_path = audit_snapshot_mod.save_uploaded_lr_document(
        file_bytes=raw_pdf_bytes,
        original_filename=f"{clean_stem}_ORIGINAL{ext}",
        lr_no=batch_id,
    )
    try:
        reg_entry = file_lifecycle_mod.record_file_creation(
            file_path=saved_path,
            file_type="bilty_pdf",
            user_name=actor_user_name,
            user_mobile=actor_user_mobile,
            file_bytes=raw_pdf_bytes,
            custom_meta={
                "is_multi_lr_original": True,
                "multi_lr_batch_id": batch_id,
                "page_count": total_pages,
                "saved_filename": saved_filename,
                "original_filename": original_filename,
                "snapshot_path": saved_path,
                "user_id": actor_user_id,
                "user_mobile": actor_user_mobile,
                "created_by": actor_user_name,
            },
            file_id=batch_id,
            initial_data={},
            user_id=actor_user_id or None,
        )
        if (
            not isinstance(reg_entry, dict)
            or not reg_entry.get("file_id")
            or file_lifecycle_mod.get_metadata_by_id(batch_id) is None
        ):
            raise RuntimeError("Lifecycle metadata registry did not persist original PDF ownership entry.")
    except Exception as exc:
        print(f"[Multi-LR Error] Failed to register original PDF '{saved_filename}' in lifecycle registry: {exc}")
        if os.path.exists(saved_path):
            try:
                os.remove(saved_path)
            except Exception as rm_exc:
                print(f"[Multi-LR Error] Failed to clean up unregistered original PDF '{saved_path}': {rm_exc}")
        raise RuntimeError(f"Failed to register original multi-LR PDF ownership metadata: {exc}") from exc
    return saved_filename, f"/snapshots/{saved_filename}"


def _extract_error_message(resp_obj: Any) -> str:
    if isinstance(resp_obj, JSONResponse):
        try:
            body = json.loads(bytes(resp_obj.body).decode("utf-8"))
            return str(body.get("message") or body.get("detail") or body.get("error_code") or "Validation failed")
        except Exception:
            return f"HTTP {resp_obj.status_code}"
    return str(resp_obj)


async def process_multi_lr_pdf(
    *,
    raw_pdf_bytes: bytes,
    original_filename: str,
    pdf_page_count: int,
    preview_bytes_list: list[bytes],
    page_labels: list[str],
    page_texts: list[str],
    page_lr_entries: list[dict[str, Any]] | None,
    model: Any,
    safety_settings: Any,
    to_gemini_schema_fn: Callable[[Any], Any],
    normalize_lr_fn: Callable[[str], str],
    clean_grno_fn: Callable[[str], str],
    actor: dict[str, Any],
    audit_snapshot_mod: Any,
    file_lifecycle_mod: Any,
    extract_single_pdf_fn: Callable[[bytes, str], Awaitable[Any]],
    precomputed_groups: list[dict[str, Any]] | None = None,
    ewb_page_indices: set[int] | None = None,
    rotations_by_page: dict[int, int] | None = None,
    max_concurrency: int = 3,
) -> Any | None:
    """Orchestrates grouping, original PDF preservation, splitting, and bounded-parallel OCR.

    Returns:
      - JSONResponse (multi_lr=True) when >= 2 LRs succeed OR >= 1 succeeds with partial failures.
      - Single ParsedDocument when 1 LR succeeds and none fail.
      - JSONResponse (422) when multiple groups are detected and all fail.
      - None when <= 1 LR group is found (caller should fall back to normal single-LR rejection/flow).
    """
    if pdf_page_count < 2 or not raw_pdf_bytes:
        return None

    if precomputed_groups is not None:
        lr_groups = list(precomputed_groups)
    else:
        if not preview_bytes_list or len(preview_bytes_list) != pdf_page_count:
            preview_bytes_list, page_texts, page_labels = await asyncio.to_thread(
                render_pdf_preview_bytes_sync, raw_pdf_bytes
            )

        # Zero-extra-call fast path when every page is already labeled with an LR number
        lr_groups = try_group_from_page_lr_entries(
            page_lr_entries,
            len(preview_bytes_list),
            normalize_lr_fn,
            clean_grno_fn,
        )
        if not lr_groups:
            lr_groups = await asyncio.to_thread(
                detect_lr_page_groups_gemini,
                model=model,
                preview_bytes_list=preview_bytes_list,
                page_labels=page_labels,
                page_texts=page_texts,
                safety_settings=safety_settings,
                to_gemini_schema_fn=to_gemini_schema_fn,
                normalize_lr_fn=normalize_lr_fn,
                clean_grno_fn=clean_grno_fn,
            )

    if len(lr_groups) < 2:
        return None

    batch_id = f"MB_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    sem_limit = max(1, int(max_concurrency))
    print(
        f"[Multi-LR] Confirmed {len(lr_groups)} LR groups in '{original_filename}' "
        f"({pdf_page_count} pages). Preserving original PDF and processing (concurrency={sem_limit})..."
    )

    try:
        source_saved_filename, source_file_url = await asyncio.to_thread(
            _save_original_pdf_sync,
            raw_pdf_bytes=raw_pdf_bytes,
            original_filename=original_filename,
            batch_id=batch_id,
            actor=actor,
            total_pages=pdf_page_count,
            audit_snapshot_mod=audit_snapshot_mod,
            file_lifecycle_mod=file_lifecycle_mod,
        )
    except Exception as exc:
        print(f"[Multi-LR Error] {exc}")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error_code": "ORIGINAL_PDF_REGISTRATION_FAILED",
                "title": "Unable to Save Original PDF",
                "message": "Failed to save ownership metadata for the uploaded multi-LR PDF. Please try again.",
                "detail": "Failed to save ownership metadata for the uploaded multi-LR PDF. Please try again.",
            },
        )

    base_stem, _ = os.path.splitext(os.path.basename(original_filename or "document.pdf"))
    safe_stem = re.sub(r"[^a-zA-Z0-9_\-\.]", "_", base_stem)[:35]
    sem = asyncio.Semaphore(sem_limit)

    async def _run_group(g_idx: int, grp: dict[str, Any]) -> tuple[int, str, Any | None, dict[str, Any] | None]:
        grp_indices = grp["page_indices"]
        lr_hint = str(grp.get("lr_number") or "").strip()
        human_pages = [i + 1 for i in grp_indices]
        lr_tag = re.sub(r"[^a-zA-Z0-9]", "", lr_hint)[:20] or f"part{g_idx + 1}"
        split_filename = f"{safe_stem}_LR_{lr_tag}.pdf"

        async with sem:
            print(
                f"[Multi-LR] Processing LR {g_idx + 1}/{len(lr_groups)} "
                f"(hint='{lr_hint}', pages={human_pages})..."
            )
            try:
                split_bytes = await asyncio.to_thread(split_pdf_bytes_by_pages, raw_pdf_bytes, grp_indices)
                precomputed_slice: dict[str, Any] | None = None
                if (
                    preview_bytes_list
                    and len(preview_bytes_list) == pdf_page_count
                    and all(0 <= i < len(preview_bytes_list) for i in grp_indices)
                ):
                    precomputed_slice = {
                        "preview_bytes": [preview_bytes_list[i] for i in grp_indices],
                        "page_texts": [
                            page_texts[i] if (page_texts and 0 <= i < len(page_texts)) else ""
                            for i in grp_indices
                        ],
                        "page_labels": [f"Page {k + 1}" for k in range(len(grp_indices))],
                        "ewb_page_indices": [
                            k for k, orig_idx in enumerate(grp_indices)
                            if ewb_page_indices and orig_idx in ewb_page_indices
                        ],
                        "rotations_by_page": {
                            k: int(rotations_by_page[orig_idx])
                            for k, orig_idx in enumerate(grp_indices)
                            if rotations_by_page and orig_idx in rotations_by_page
                        },
                    }
                tok = _CURRENT_SPLIT_PAGES.set(precomputed_slice) if precomputed_slice is not None else None
                try:
                    res = await extract_single_pdf_fn(split_bytes, split_filename)
                finally:
                    if tok is not None:
                        _CURRENT_SPLIT_PAGES.reset(tok)
                if isinstance(res, JSONResponse):
                    err_msg = _extract_error_message(res)
                    print(f"[Multi-LR] Group {g_idx + 1} rejected ({res.status_code}): {err_msg}")
                    return g_idx, "fail", None, {
                        "group_index": g_idx,
                        "lr_number": lr_hint,
                        "pages": human_pages,
                        "error": err_msg,
                    }
                return g_idx, "ok", res, None
            except Exception as exc:
                err_msg = str(getattr(exc, "detail", None) or exc)
                print(f"[Multi-LR] Group {g_idx + 1} failed independently: {err_msg}")
                return g_idx, "fail", None, {
                    "group_index": g_idx,
                    "lr_number": lr_hint,
                    "pages": human_pages,
                    "error": err_msg,
                }

    results = await asyncio.gather(*[_run_group(i, g) for i, g in enumerate(lr_groups)])
    results.sort(key=lambda item: item[0])

    docs_out: list[dict[str, Any]] = []
    single_doc_obj: Any = None
    failed_groups: list[dict[str, Any]] = []

    for _, status, res, fail_info in results:
        if status == "fail" and fail_info is not None:
            failed_groups.append(fail_info)
            continue
        if res is None:
            continue
        doc_dict = res.model_dump() if hasattr(res, "model_dump") else dict(res)
        doc_dict["multi_lr_batch_id"] = batch_id
        doc_dict["source_filename"] = original_filename
        doc_dict["source_total_pages"] = pdf_page_count
        doc_dict["source_file_url"] = source_file_url
        doc_dict["source_saved_filename"] = source_saved_filename
        doc_dict["group_index"] = len(docs_out)
        doc_dict["group_count"] = len(lr_groups)
        docs_out.append(doc_dict)
        if single_doc_obj is None:
            single_doc_obj = res

    if docs_out:
        total_ok = len(docs_out)
        for idx_ok, d_ok in enumerate(docs_out):
            d_ok["group_index"] = idx_ok
            d_ok["group_count"] = total_ok

        if total_ok == 1 and not failed_groups and single_doc_obj is not None:
            return single_doc_obj

        return JSONResponse(
            content={
                "success": True,
                "multi_lr": True,
                "batch_id": batch_id,
                "source_filename": original_filename,
                "source_file_url": source_file_url,
                "source_saved_filename": source_saved_filename,
                "total_pages": pdf_page_count,
                "lr_count": total_ok,
                "failed_count": len(failed_groups),
                "failed_groups": failed_groups,
                "documents": docs_out,
            }
        )

    return JSONResponse(
        status_code=422,
        content={
            "success": False,
            "error_code": "MULTI_LR_FAILED",
            "title": "Unable to Extract LRs",
            "message": "Multiple LRs were detected in the PDF, but none could be extracted cleanly. Please review the PDF and try again.",
            "detail": "Multiple LRs were detected in the PDF, but none could be extracted cleanly. Please review the PDF and try again.",
            "source_file_url": source_file_url,
            "source_saved_filename": source_saved_filename,
            "failed_groups": failed_groups,
        },
    )


def make_single_pdf_upload(pdf_bytes: bytes, filename: str) -> UploadFile:
    """Wraps split PDF bytes as a Starlette/FastAPI UploadFile for reuse of existing handler."""
    return UploadFile(
        file=io.BytesIO(pdf_bytes),
        filename=filename,
        headers={"content-type": "application/pdf"},
    )
