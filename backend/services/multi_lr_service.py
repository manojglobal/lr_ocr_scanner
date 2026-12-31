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
import io
import json
import os
import re
import time
import uuid
from datetime import datetime
from typing import Any, Awaitable, Callable

import fitz
import google.generativeai as genai
from fastapi import UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class MultiLrGroupSchema(BaseModel):
    lr_number: str
    pages: list[int]


class MultiLrGroupingResponse(BaseModel):
    groups: list[MultiLrGroupSchema]


class PageTriageItem(BaseModel):
    page: str
    is_consignment_note: bool = False
    is_new_lr_start: bool = False
    lr_number: str = ""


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
        parsed = _safe_parse_json(resp.text or "")
        raw_pages = parsed.get("pages") if isinstance(parsed, dict) else None
        if not isinstance(raw_pages, list) or not raw_pages:
            print(f"[Multi-LR Triage] Empty/invalid response (duration={elapsed_s:.2f}s {diag_str}); falling back.")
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

    if not page_info:
        return None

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
            "5. Never create a separate LR group for a standalone invoice/E-Way Bill that belongs to an LR.\n"
            "6. If all pages actually belong to a single LR, return 1 group with all pages.\n"
            "7. Use 1-based page numbers."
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
                res = await extract_single_pdf_fn(split_bytes, split_filename)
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
