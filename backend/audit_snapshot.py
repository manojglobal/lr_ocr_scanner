import os
import io
import re
import json
import base64
import hashlib
import uuid
import shutil
import threading
from typing import Any
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXPORT_DIR = os.path.join(BASE_DIR, "export")
UPLOAD_LR_DIR = os.path.join(EXPORT_DIR, "upload_LR")
SNAPSHOTS_EXCEL_DIR = os.path.join(EXPORT_DIR, "snapshots_excel")
AUDIT_LOG_FILE = os.path.join(EXPORT_DIR, "export_audit_log.json")
_audit_lock = threading.RLock()

os.makedirs(UPLOAD_LR_DIR, exist_ok=True)
os.makedirs(SNAPSHOTS_EXCEL_DIR, exist_ok=True)

# Legacy compatibility fallback directories
EXPORTS_DIR = os.path.join(BASE_DIR, "exports")
SNAPSHOTS_DIR = os.path.join(EXPORTS_DIR, "snapshots")

# -------------------------------------------------------------
# SNAPSHOTS STORAGE IN SNAPSHOTS_DIR
# Saves every uploaded LR document, audit Excel, and user-downloaded Excel
# with unique, descriptive filenames, timestamps, and IDs. Never overwrites historical files.
# Easily searchable via CMD and PowerShell.
# -------------------------------------------------------------
AUDIT_EXCEL_FILENAME = "audit_export.xlsx"
USER_EXCEL_FILENAME = "user_export.xlsx"
LR_DOC_PREFIX = "LR_"
USER_EXPORT_PREFIX = "USER_EXPORT_"
AUDIT_EXPORT_PREFIX = "AUDIT_EXPORT_"
USER_REPORT_PREFIX = "LR_Report_"
AUDIT_REPORT_PREFIX = "Audit_LR_Report_"

_filename_reservation_lock = threading.Lock()
_reserved_audit_filenames = set()

def generate_export_filenames(dt: datetime | None = None) -> tuple[str, str]:
    """
    Generates collision-free synchronized user and audit filenames with exact matching timestamps:
    User: LR_Report_DD_MM_YYYY_HH_MM_SS.xlsx
    Audit: Audit_LR_Report_DD_MM_YYYY_HH_MM_SS.xlsx

    When multiple exports happen within the same second, an incremental sequence suffix
    (_1, _2, etc.) is appended consistently to both:
    User: LR_Report_DD_MM_YYYY_HH_MM_SS_1.xlsx
    Audit: Audit_LR_Report_DD_MM_YYYY_HH_MM_SS_1.xlsx
    """
    now_dt = dt or datetime.now()
    base_ts = now_dt.strftime("%d_%m_%Y_%H_%M_%S")

    with _filename_reservation_lock:
        counter = 0
        while True:
            suffix = f"_{counter}" if counter > 0 else ""
            user_name = f"LR_Report_{base_ts}{suffix}.xlsx"
            audit_name = f"Audit_LR_Report_{base_ts}{suffix}.xlsx"

            audit_path = os.path.join(SNAPSHOTS_EXCEL_DIR, audit_name)
            if not os.path.exists(audit_path) and audit_name not in _reserved_audit_filenames:
                _reserved_audit_filenames.add(audit_name)
                if len(_reserved_audit_filenames) > 2000:
                    _reserved_audit_filenames.clear()
                    _reserved_audit_filenames.add(audit_name)
                return user_name, audit_name
            counter += 1


def safe_atomic_write(target_path: str, data: bytes) -> None:
    """
    Safely writes binary data to target_path using atomic replacement to prevent
    file corruption, incomplete writes, or file-lock issues.
    """
    target_dir = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(target_dir, exist_ok=True)
    temp_name = f".tmp_{uuid.uuid4().hex}_{os.path.basename(target_path)}"
    temp_path = os.path.join(target_dir, temp_name)
    try:
        with open(temp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, target_path)
    except Exception as e:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass
        raise e


def save_uploaded_lr_document(file_bytes: bytes, original_filename: str = "", lr_no: str = "") -> tuple[str, str]:
    """
    Saves every user-uploaded LR document into SNAPSHOTS_DIR with a unique,
    descriptive filename containing timestamp, unique ID, LR number, and original name.
    Never overwrites historical files. Easily searchable in CMD/PowerShell (Filter: LR_*).
    Returns (filename, absolute_path).
    """
    now_dt = datetime.now()
    timestamp = now_dt.strftime("%Y%m%d_%H%M%S")
    uid = uuid.uuid4().hex[:6]

    lr_clean = re.sub(r"[^a-zA-Z0-9]", "", str(lr_no or "")).strip()[:20]
    lr_tag = f"_LR_{lr_clean}" if lr_clean else ""

    orig_base = os.path.basename(original_filename or "uploaded_doc")
    orig_name, orig_ext = os.path.splitext(orig_base)
    if not orig_ext:
        orig_ext = ".pdf" if file_bytes.startswith(b"%PDF") else ".jpg"
    orig_ext = orig_ext.lower()
    if orig_ext == ".jpeg":
        orig_ext = ".jpg"

    clean_orig = re.sub(r"[^a-zA-Z0-9_\-]", "_", orig_name).strip("_")[:30]
    clean_orig_part = f"_{clean_orig}" if clean_orig else ""

    filename = f"LR_{timestamp}_{uid}{lr_tag}{clean_orig_part}{orig_ext}"
    target_path = os.path.join(UPLOAD_LR_DIR, filename)

    safe_atomic_write(target_path, file_bytes)
    return filename, target_path


def save_snapshot_excel(
    audit_bytes: bytes,
    export_id: str,
    lr_count: int = 1,
    lr_tag: str = "",
    prefix: str = "GR_Import_BNF",
    audit_filename: str | None = None
) -> tuple[str, str]:
    """
    Saves the backend snapshot audit Excel file into backend/export/snapshots_excel/
    using unique, descriptive filenames with matching timestamp.
    Never overwrites historical files. Easily searchable in CMD/PowerShell.
    Returns (audit_filename, audit_path).
    """
    if not audit_filename:
        _, audit_filename = generate_export_filenames()
    audit_path = os.path.join(SNAPSHOTS_EXCEL_DIR, audit_filename)
    safe_atomic_write(audit_path, audit_bytes)
    return audit_filename, audit_path


def save_dual_exports(
    user_bytes: bytes,
    audit_bytes: bytes,
    export_id: str,
    lr_count: int = 1,
    lr_tag: str = "",
    prefix: str = "GR_Import_BNF",
    user_filename: str | None = None,
    audit_filename: str | None = None
) -> tuple[str, str, str, str]:
    """
    Saves backend audit snapshot copy into backend/export/snapshots_excel/.
    Does NOT save user_bytes to disk on backend (streamed dynamically to user).
    Returns (user_filename, "", audit_filename, audit_path).
    """
    if not user_filename or not audit_filename:
        gen_user, gen_audit = generate_export_filenames()
        user_filename = user_filename or gen_user
        audit_filename = audit_filename or gen_audit

    audit_filename, audit_path = save_snapshot_excel(
        audit_bytes=audit_bytes,
        export_id=export_id,
        lr_count=lr_count,
        lr_tag=lr_tag,
        prefix=prefix,
        audit_filename=audit_filename
    )
    # User-downloaded Excel is NOT saved to disk in backend as requested
    return user_filename, "", audit_filename, audit_path


def resolve_file_path(filename: str) -> str | None:
    """
    Resolves the absolute path for an exported file or LR document by searching
    backend/export/upload_LR, backend/export/snapshots_excel, and legacy folders.
    Note: For user-facing downloads (USER_EXPORT_*), snapshots are never returned
    as direct file paths to ensure the clean user report is always served.
    """
    if not filename:
        return None
    safe_name = os.path.basename(filename)
    is_user_export = safe_name.startswith("USER_EXPORT_") or safe_name.startswith("LR_Report_")

    # 1. Direct path in upload_LR
    p_lr = os.path.join(UPLOAD_LR_DIR, safe_name)
    if os.path.isfile(p_lr):
        return p_lr

    # 2. Direct path in snapshots_excel (only for audit/snapshot files, never user exports)
    if not is_user_export:
        p_snap = os.path.join(SNAPSHOTS_EXCEL_DIR, safe_name)
        if os.path.isfile(p_snap):
            return p_snap

    # 3. Direct path in legacy SNAPSHOTS_DIR
    if not is_user_export:
        p1 = os.path.join(SNAPSHOTS_DIR, safe_name)
        if os.path.isfile(p1):
            return p1

    # 4. Direct path in legacy EXPORTS_DIR
    p2 = os.path.join(EXPORTS_DIR, safe_name)
    if os.path.isfile(p2):
        return p2

    # 5. Direct path in legacy uploads
    p3 = os.path.join(BASE_DIR, "uploads", safe_name)
    if os.path.isfile(p3):
        return p3

    # 6. Search in snapshots_excel by export ID (only for audit/snapshot requests, never user exports)
    if not is_user_export and os.path.isdir(SNAPSHOTS_EXCEL_DIR):
        for fn in os.listdir(SNAPSHOTS_EXCEL_DIR):
            if fn == safe_name:
                return os.path.join(SNAPSHOTS_EXCEL_DIR, fn)
            clean_id = safe_name.replace(".xlsx", "").replace("AUDIT_EXPORT_", "")
            if clean_id and clean_id in fn:
                return os.path.join(SNAPSHOTS_EXCEL_DIR, fn)

    # 7. Search in upload_LR by exact name
    if os.path.isdir(UPLOAD_LR_DIR):
        for fn in os.listdir(UPLOAD_LR_DIR):
            if fn == safe_name:
                return os.path.join(UPLOAD_LR_DIR, fn)

    return None


def resolve_snapshot_path(filename: str) -> str | None:
    """
    Specifically resolves an internal audit snapshot workbook in backend/export/snapshots_excel/.
    """
    if not filename:
        return None
    safe_name = os.path.basename(filename)
    p_snap = os.path.join(SNAPSHOTS_EXCEL_DIR, safe_name)
    if os.path.isfile(p_snap):
        return p_snap

    if safe_name.startswith("LR_Report_"):
        audit_name = f"Audit_{safe_name}"
        p_audit = os.path.join(SNAPSHOTS_EXCEL_DIR, audit_name)
        if os.path.isfile(p_audit):
            return p_audit

    audit_name = safe_name if safe_name.startswith("AUDIT_") else f"AUDIT_EXPORT_{safe_name.replace('USER_EXPORT_', '')}"
    p_audit = os.path.join(SNAPSHOTS_EXCEL_DIR, audit_name)
    if os.path.isfile(p_audit):
        return p_audit

    # Search by export ID
    exp_match = re.search(r'EXP_[0-9]+_[a-f0-9]+', safe_name)
    if exp_match and os.path.isdir(SNAPSHOTS_EXCEL_DIR):
        exp_id = exp_match.group(0)
        for fn in os.listdir(SNAPSHOTS_EXCEL_DIR):
            if exp_id in fn and fn.endswith(".xlsx"):
                return os.path.join(SNAPSHOTS_EXCEL_DIR, fn)

    return None


def get_font(size: int, bold: bool = False):
    """Safely loads standard TrueType font on Windows/Linux or falls back to default."""
    font_names = ["calibrib.ttf" if bold else "calibri.ttf", "arialbd.ttf" if bold else "arial.ttf", "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"]
    for fn in font_names:
        try:
            return ImageFont.truetype(fn, size)
        except Exception:
            pass
    try:
        return ImageFont.load_default()
    except Exception:
        return None


LR_FORMAT_58_HEADERS = [
    "Branch", "GrNo", "GrDate", "GrType", "Customer", "CustomerDepartment",
    "Countername", "TransitDays", "Origen", "Destination", "PickupPoint",
    "DeliveryPoint", "Consignor", "ConsignorGST", "Consignee", "ConsigneeGST",
    "ProductName", "Packing", "PMark", "Goods", "VehicleNo", "VehicleTypeName",
    "DriverName", "DriverMobileNo", "DrivingLicenseNo", "DrivingValidUpto",
    "LoadingStartDate", "Freight", "OtherAmount", "CGST", "SGST", "IGST",
    "Received", "Advance", "CollectionBranch", "FTL", "PCS", "OrderWeight",
    "ActualWeight", "ChargableWeight", "ContractWeight", "ExtraMt",
    "CustomerRefcode", "staxpaidby", "DeliveryType", "EwayBillNo",
    "EwayBillDate", "ValidUpto", "InvoiceNo", "InvoieDate",
    "ValueOfGoods", "viaborder",
    "ExpectedDeliveryDate", "Reference", "ShipmentNo",
    "OrderNo", "OrderDate", "LoadingTime"
]
LR_FORMAT_52_HEADERS = LR_FORMAT_58_HEADERS
LR_FORMAT_49_HEADERS = LR_FORMAT_58_HEADERS
BNF_58_COLUMNS = LR_FORMAT_58_HEADERS
BNF_52_COLUMNS = LR_FORMAT_58_HEADERS
BNF_49_COLUMNS = LR_FORMAT_58_HEADERS
BNF_50_COLUMNS = LR_FORMAT_58_HEADERS

_XLSX_EXTRACTION_CACHE: dict[tuple[str, float], list] = {}

def _clean_str(s: str) -> str:
    return "".join(c for c in str(s).lower() if c.isalnum())


def _clean_mobile(mobile: Any) -> str:
    digits = re.sub(r"\D", "", str(mobile or ""))
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    return digits


def _strip_heavy_media(obj: Any) -> Any:
    """Recursively removes large raw base64 image strings from JSON payloads to ensure high performance and user sync."""
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if k in ("preview_image", "thumbnail_image", "imageSrc", "raw_image_bytes") and isinstance(v, str) and (v.startswith("data:image/") or len(v) > 500):
                continue
            cleaned[k] = _strip_heavy_media(v)
        return cleaned
    elif isinstance(obj, list):
        return [_strip_heavy_media(item) for item in obj]
    return obj


def _extract_docs_from_xlsx(filename: str) -> list:
    """Extracts consignment data rows from exported Excel workbook for UI display."""
    if not filename:
        return []
    fp = resolve_file_path(filename)
    if not fp or not os.path.isfile(fp):
        return []
    wb = None
    try:
        mtime = os.path.getmtime(fp)
        cache_key = (fp, mtime)
        cached = _XLSX_EXTRACTION_CACHE.get(cache_key)
        if cached is not None:
            return cached

        import openpyxl
        wb = openpyxl.load_workbook(fp, data_only=True, read_only=True)
        sheet_name = "Sheet1" if "Sheet1" in wb.sheetnames else wb.sheetnames[0]
        ws = wb[sheet_name]

        row_iter = ws.iter_rows(values_only=True)
        row1 = next(row_iter, None)
        if row1 is None:
            return []

        first_val = str(row1[0] or "").strip() if len(row1) > 0 else ""
        if first_val.lower().startswith("user name"):
            # Headers are at row 5
            header_tuple = row1
            for _ in range(4):
                header_tuple = next(row_iter, None)
                if header_tuple is None:
                    return []
        else:
            header_tuple = row1

        headers = [str(v or "").strip() for v in header_tuple]
        records = []
        for row_vals in row_iter:
            row_dict = {}
            has_data = False
            for c_idx, h in enumerate(headers):
                v = row_vals[c_idx] if c_idx < len(row_vals) else None
                if h:
                    row_dict[h] = str(v) if v is not None else ""
                if v is not None and str(v).strip():
                    has_data = True
            if has_data:
                records.append({
                    "filename": filename,
                    "data": row_dict
                })

        if len(_XLSX_EXTRACTION_CACHE) > 200:
            _XLSX_EXTRACTION_CACHE.clear()
        _XLSX_EXTRACTION_CACHE[cache_key] = records
        return records
    except Exception:
        return []
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass


_SNAPSHOT_DATE_COLS = {
    "GrDate", "DrivingValidUpto", "LoadingStartDate", "EwayBillDate",
    "ValidUpto", "InvoieDate", "ExpectedDeliveryDate", "OrderDate",
    "Loading Start date *", "Valid Upto", "Valid Up to *", "stockdt", "stockdt ",
}


def _format_snapshot_date(val: Any) -> str:
    if val in (None, ""):
        return ""
    s = str(val).strip()
    s = re.sub(r'T\d{2}:.*$', '', s)
    s = re.sub(r'\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp][Mm])?.*$', '', s).strip()
    m_dmy = re.match(r'^(\d{1,2})[\/\-\.](\d{1,2})[\/\-\.](\d{2,4})$', s)
    if m_dmy:
        d_i, m_i, y_raw = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        y_i = y_raw + 2000 if y_raw < 100 else y_raw
        try:
            return datetime(y_i, m_i, d_i).strftime("%d-%m-%Y")
        except ValueError:
            return ""
    m_ymd = re.match(r'^(\d{4})[\/\-\.](\d{1,2})[\/\-\.](\d{1,2})$', s)
    if m_ymd:
        try:
            return datetime(int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))).strftime("%d-%m-%Y")
        except ValueError:
            return ""
    return s


def _format_snapshot_time(val: Any) -> str:
    if val in (None, ""):
        return ""
    s = str(val).strip()
    if re.search(r'[A-Za-z]', s):
        return ""
    m24 = re.match(r'^(\d{1,2}):(\d{2})(?::(\d{2}))?$', s)
    if m24:
        h, m_i = int(m24.group(1)), int(m24.group(2))
        sec = int(m24.group(3)) if m24.group(3) is not None else 0
        if 0 <= h <= 23 and 0 <= m_i <= 59 and 0 <= sec <= 59:
            return f"{h:02d}:{m_i:02d}"
    return ""


def _normalize_snapshot_value(col: str, val: str) -> str:
    if not val or val == "-":
        return val
    if col in _SNAPSHOT_DATE_COLS:
        fmt = _format_snapshot_date(val)
        return fmt if fmt else "-"
    if col == "LoadingTime":
        fmt = _format_snapshot_time(val)
        return fmt if fmt else "-"
    return val


def _get_val_from_dict(d: dict, col: str) -> str:
    if not isinstance(d, dict):
        return "-"
    if col in d and d[col] not in (None, ""):
        return _normalize_snapshot_value(col, str(d[col]))
    alias_map = {
        "Branch": ("branchrefcode", "branch"),
        "GrNo": ("grno (*)", "grno", "LR No *", "lrno", "biltyno"),
        "GrDate": ("grdt *", "grdt", "stockdt", "date"),
        "GrType": ("grtype", "grtype(Don’t know)"),
        "Customer": ("Customer Name *", "Customer Name", "customer"),
        "CustomerDepartment": ("Depatment Name", "Department Name", "department"),
        "Countername": ("Counter name", "Counter", "counter"),
        "TransitDays": ("Transit Days", "transit_days"),
        "Origen": ("orgrefcode", "from", "origin"),
        "Destination": ("destrefcode", "to", "destination"),
        "PickupPoint": ("pickup_point", "pickuppoint", "Origen", "orgrefcode", "from", "origin"),
        "DeliveryPoint": ("delivery_point", "deliverypoint", "Destination", "destrefcode", "to", "destination"),
        "Consignor": ("cngr *", "cngr", "consignor"),
        "ConsignorGST": ("cngrgstno *", "cngrgstno"),
        "Consignee": ("cnge *", "cnge", "consignee"),
        "ConsigneeGST": ("cngegstno *", "cngegstno"),
        "ProductName": ("product_type", "Product Type", "productcode"),
        "Packing": ("packing",),
        "PMark": ("pmark",),
        "Goods": ("goods",),
        "VehicleNo": ("Vehicle No *", "vehno"),
        "VehicleTypeName": ("Vehicle Type *", "Vehicle Type", "vehtype"),
        "DriverName": ("Driver Name *", "driver_name"),
        "DriverMobileNo": ("Mobile no   *", "Mobile No", "mobile_no"),
        "DrivingLicenseNo": ("Liscense No *", "License No", "license_no"),
        "DrivingValidUpto": ("Valid Up to *", "valid_upto"),
        "LoadingStartDate": ("Loading Start date *", "grdt *", "grdt", "date"),
        "Freight": ("freight  *", "freight"),
        "OtherAmount": ("oamount",),
        "CGST": ("cgst",),
        "SGST": ("sgst",),
        "IGST": ("igst",),
        "Received": ("received",),
        "Advance": ("advance",),
        "CollectionBranch": ("collectionstncode",),
        "FTL": ("ftl",),
        "PCS": ("pckgs", "bookedpckgs", "stockpckgs"),
        "OrderWeight": ("Order Weight",),
        "ActualWeight": ("aweight", "bookedaweight", "stockaweight"),
        "ChargableWeight": ("cweight", "bookedcweight", "stockcweight"),
        "ContractWeight": ("Contract wt",),
        "ExtraMt": ("Extra Mt",),
        "CustomerRefcode": ("custrefcode",),
        "DeliveryType": ("dlvtype",),
        "EwayBillNo": ("ewaybillno",),
        "EwayBillDate": ("ewaybilldt", "eway_bill_date", "E-Way Bill Date", "GrDate", "grdt *", "grdt", "stockdt", "date"),
        "ValidUpto": ("Valid Upto", "validupto"),
        "InvoiceNo": ("invoiceno",),
        "InvoieDate": ("invoiedt",),
        "ValueOfGoods": ("valgoods",),
        "ExpectedDeliveryDate": ("expected_delivery_date", "expecteddeliverydate", "Expected Delivery Date"),
        "Reference": ("reference", "Reference No", "reference_no", "ref_no"),
        "ShipmentNo": ("shipment_no", "shipmentno", "Shipment No *", "Shipment No"),
        "OrderNo": ("order_no", "orderno", "Order No *", "Order No"),
        "OrderDate": ("order_date", "orderdate", "orderdt", "Order Date *", "Order Date"),
        "LoadingTime": ("loading_time", "loadingtime", "Loading Time *", "Loading Time"),
    }
    for alias in alias_map.get(col, ()):
        if alias in d and d[alias] not in (None, ""):
            return _normalize_snapshot_value(col, str(d[alias]))
    norm_col = _clean_str(col)
    for k, v in d.items():
        if _clean_str(k) == norm_col and v not in (None, ""):
            return _normalize_snapshot_value(col, str(v))
    if col in ("Customer", "Customer Name *"):
        return str(d.get("cngr *") or d.get("cngr") or d.get("consignor") or "-")
    if col in ("GrNo", "LR No *"):
        return str(d.get("grno") or d.get("biltyno") or "-")
    if col == "BNF LR No":
        return str(d.get("BNF LR No") or d.get("bnf lr no") or d.get("bnflrno") or d.get("bnflr") or "-")
    if col in ("LoadingStartDate", "Loading Start date *"):
        return str(d.get("grdt") or d.get("date") or "-")
    if col == "EwayBillDate":
        return str(d.get("ewaybilldt") or d.get("grdt") or d.get("GrDate") or d.get("date") or "-")
    if col == "PickupPoint":
        return str(d.get("orgrefcode") or d.get("Origen") or d.get("from") or "-")
    if col == "DeliveryPoint":
        return str(d.get("destrefcode") or d.get("Destination") or d.get("to") or "-")
    if col in ("ValidUpto", "Valid Upto"):
        return str(d.get("validupto") or "-")
    if col in ("stockdt ", "stockdt"):
        return str(d.get("stockdt") or d.get("grdt") or "-")
    return "-"

def generate_lightweight_snapshot(
    export_id: str,
    filename: str,
    user_name: str,
    user_mobile: str,
    documents: list,
    file_bytes: bytes | None = None,
    audit_filename: str | None = None,
    user_export_filename: str | None = None,
    user_id: str | None = None,
) -> dict:
    timestamp_str = datetime.now().strftime("%d-%b-%Y %I:%M %p")

    clean_docs = []
    for d in documents:
        if isinstance(d, dict):
            c_doc = {
                "filename": d.get("filename") or "document.jpg",
                "document_title": d.get("document_title") or "Document",
                "lr_document_filename": d.get("lr_document_filename") or d.get("saved_filename"),
                "data": d.get("data") or {}
            }
            clean_docs.append(c_doc)
        elif hasattr(d, "data"):
            clean_docs.append({
                "filename": getattr(d, "filename", "document.jpg"),
                "document_title": getattr(d, "document_title", "Document"),
                "lr_document_filename": getattr(d, "lr_document_filename", getattr(d, "saved_filename", None)),
                "data": getattr(d, "data", {})
            })

    u_fn = user_export_filename or filename
    a_fn = audit_filename or (f"audit_{filename}" if not filename.startswith("AUDIT_") else filename)

    return {
        "export_id": export_id,
        "filename": u_fn,
        "file_name": u_fn,
        "user_export_filename": u_fn,
        "audit_filename": a_fn,
        "audit_export_filename": a_fn,
        "download_url": f"/api/download-export/{u_fn}",
        "audit_download_url": f"/api/download-audit-export/{a_fn}",
        "snapshot_filename": a_fn,
        "snapshot_path": os.path.join(SNAPSHOTS_EXCEL_DIR, a_fn),
        "snapshot_url": f"/api/download-audit-export/{a_fn}",
        "snapshot_base64": None,
        "snapshot_size_kb": None,
        "exported_by": user_name,
        "user_name": user_name,
        "user": user_name,
        "mobile": user_mobile,
        "user_mobile": user_mobile,
        "user_id": user_id or "",
        "timestamp": timestamp_str,
        "iso_timestamp": datetime.now().astimezone().isoformat(),
        "total_lrs": len(documents),
        "lr_count": len(documents),
        "documents": clean_docs
    }


def purge_exports_older_than(days: int = 30) -> list[str]:
    """
    Automatically deletes exported Excel files, visual snapshots, and history/data
    when older than 30 days.
    """
    purged: list[str] = []
    now = datetime.now()
    cutoff_seconds = days * 86400

    if os.path.exists(AUDIT_LOG_FILE):
        try:
            with open(AUDIT_LOG_FILE, "r", encoding="utf-8") as f:
                logs = json.load(f)
        except Exception:
            logs = []

        kept_logs = []
        for entry in logs:
            ts_str = entry.get("iso_timestamp") or entry.get("created_at") or entry.get("timestamp")
            entry_dt = None
            if ts_str:
                for fmt in (
                    "%Y-%m-%dT%H:%M:%S%z",
                    "%Y-%m-%dT%H:%M:%S",
                    "%d-%b-%Y %I:%M:%S %p",
                    "%d-%b-%Y %I:%M %p",
                    "%Y-%m-%d %H:%M:%S"
                ):
                    try:
                        clean_ts = ts_str.replace("Z", "+00:00")[:19]
                        entry_dt = datetime.strptime(clean_ts, fmt[:19])
                        break
                    except Exception:
                        pass

            is_expired = False
            if entry_dt:
                age_seconds = (now - entry_dt).total_seconds()
                if age_seconds >= cutoff_seconds:
                    is_expired = True

            if is_expired:
                # 1. Delete Snapshot Excel file from snapshots_excel
                a_fname = entry.get("audit_filename") or entry.get("audit_export_filename") or entry.get("filename")
                if a_fname:
                    for folder in (SNAPSHOTS_EXCEL_DIR, EXPORTS_DIR):
                        fpath = os.path.join(folder, a_fname)
                        if os.path.isfile(fpath):
                            try:
                                os.remove(fpath)
                                purged.append(a_fname)
                            except Exception:
                                pass

                # 2. Delete source LR document from upload_LR
                sname = entry.get("snapshot_filename") or entry.get("lr_document_filename")
                if sname:
                    for folder in (UPLOAD_LR_DIR, SNAPSHOTS_DIR):
                        spath = os.path.join(folder, sname)
                        if os.path.isfile(spath):
                            try:
                                os.remove(spath)
                                purged.append(sname)
                            except Exception:
                                pass
            else:
                kept_logs.append(entry)

        if len(kept_logs) != len(logs):
            try:
                safe_atomic_write(AUDIT_LOG_FILE, json.dumps(kept_logs, indent=2).encode("utf-8"))
            except Exception as p_err:
                print(f"[Audit Snapshot] Failed to save purged audit log: {p_err}")

    # Sweep any loose .xlsx files in exports older than 30 days
    if os.path.isdir(EXPORTS_DIR):
        for fn in os.listdir(EXPORTS_DIR):
            if fn.lower().endswith(".xlsx"):
                fp = os.path.join(EXPORTS_DIR, fn)
                try:
                    mtime = os.path.getmtime(fp)
                    if (now.timestamp() - mtime) >= cutoff_seconds:
                        os.remove(fp)
                        purged.append(fn)
                except Exception:
                    pass

    return purged


_purge_state_lock = threading.Lock()
_last_purge_ts: float = 0.0
_purge_in_progress: bool = False


def schedule_purge_if_due(days: int = 30, min_interval_seconds: int = 3600) -> None:
    """Runs 30-day retention cleanup asynchronously on a daemon thread at most once per interval."""
    global _last_purge_ts, _purge_in_progress
    now_ts = datetime.now().timestamp()
    with _purge_state_lock:
        if _purge_in_progress or (now_ts - _last_purge_ts) < min_interval_seconds:
            return
        _purge_in_progress = True
        _last_purge_ts = now_ts

    def _run_purge():
        global _purge_in_progress
        try:
            with _audit_lock:
                purge_exports_older_than(days=days)
        except Exception:
            pass
        finally:
            with _purge_state_lock:
                _purge_in_progress = False

    threading.Thread(target=_run_purge, daemon=True).start()


def record_export_audit(audit_entry: dict):
    """Appends export audit record to audit log JSON and triggers throttled retention purge."""
    schedule_purge_if_due(days=30)
    with _audit_lock:
        logs = []
        if os.path.exists(AUDIT_LOG_FILE):
            try:
                with open(AUDIT_LOG_FILE, "r", encoding="utf-8") as f:
                    logs = json.load(f)
            except Exception:
                logs = []
        
        # Ensure mandatory fields
        if "filename" in audit_entry and "download_url" not in audit_entry:
            audit_entry["download_url"] = f"/api/download-export/{audit_entry['filename']}"
        if "iso_timestamp" not in audit_entry:
            audit_entry["iso_timestamp"] = datetime.now().astimezone().isoformat()
        if "lr_count" not in audit_entry and "total_lrs" in audit_entry:
            audit_entry["lr_count"] = audit_entry["total_lrs"]
        if "user" not in audit_entry:
            audit_entry["user"] = audit_entry.get("exported_by") or audit_entry.get("user_name") or "Logistics User"

        audit_entry = _strip_heavy_media(audit_entry)
        logs.insert(0, audit_entry)
        # Keep last 500 exports
        if len(logs) > 500:
            logs = logs[:500]

        logs = _strip_heavy_media(logs)
        safe_atomic_write(AUDIT_LOG_FILE, json.dumps(logs, indent=2).encode("utf-8"))


def _audit_item_matches_target(item: dict[str, Any], clean_target: str) -> bool:
    """Checks if an audit log entry corresponds to target export_id or filename."""
    eid = str(item.get("export_id") or "").strip()
    fn = str(item.get("filename") or "").strip()
    afn = str(item.get("audit_export_filename") or item.get("audit_filename") or "").strip()
    tgt_low = clean_target.lower()
    if not clean_target:
        return False
    if clean_target == eid or tgt_low == fn.lower() or tgt_low == afn.lower():
        return True
    if len(clean_target) >= 8 and ((fn and clean_target in fn) or (afn and clean_target in afn)):
        return True
    if tgt_low.startswith("audit_") and fn and tgt_low == f"audit_{fn.lower()}":
        return True
    return False


def _is_audit_item_owned_by(
    item: dict[str, Any],
    user_mobile: str | None = None,
    user_id: str | None = None,
) -> bool:
    """Checks audit entry ownership: user_id primary, mobile fallback when user_id absent, rejects conflicts."""
    if not isinstance(item, dict):
        return False
    req_uid = str(user_id or "").strip()
    item_uid = str(item.get("user_id") or "").strip()
    clean_req_mob = _clean_mobile(user_mobile)
    clean_item_mob = _clean_mobile(item.get("mobile") or item.get("user_mobile"))

    if req_uid and item_uid and req_uid != item_uid:
        return False
    if clean_req_mob and clean_item_mob and clean_req_mob != clean_item_mob:
        return False
    if item_uid:
        return bool(req_uid and req_uid == item_uid)
    if clean_item_mob:
        return bool(clean_req_mob and clean_req_mob == clean_item_mob)
    return False


def is_export_owned_by(
    target_or_filename: str,
    user_mobile: str | None = None,
    user_id: str | None = None,
) -> bool:
    """Verifies via AUDIT_LOG_FILE that target export/file belongs to authenticated user."""
    clean_mob = _clean_mobile(user_mobile)
    clean_uid = str(user_id or "").strip()
    clean_target = os.path.basename(str(target_or_filename or "")).strip()
    if (not clean_mob and not clean_uid) or not clean_target:
        return False
    with _audit_lock:
        if not os.path.exists(AUDIT_LOG_FILE):
            return False
        try:
            with open(AUDIT_LOG_FILE, "r", encoding="utf-8") as f:
                logs = json.load(f)
        except Exception:
            return False
        for item in logs:
            if _is_audit_item_owned_by(item, user_mobile=clean_mob, user_id=clean_uid) and _audit_item_matches_target(item, clean_target):
                return True
        return False


def delete_export_audit(
    target: str,
    user_mobile: str | None = None,
    user_id: str | None = None,
) -> bool:
    """
    Deletes an export record and its physical files from the backend.
    When user_mobile or user_id is provided, enforces strict ownership before deleting any file or entry.
    """
    with _audit_lock:
        clean_target = os.path.basename(str(target or "")).strip()
        if not clean_target:
            return False

        scoped = (user_mobile is not None) or (user_id is not None)
        clean_mob = _clean_mobile(user_mobile) if user_mobile is not None else ""
        clean_uid = str(user_id or "").strip()
        if scoped and not clean_mob and not clean_uid:
            return False

        deleted_any = False
        allowed_filenames: set[str] = set()

        # 1. Inspect and update AUDIT_LOG_FILE first (strictly verifying owner when scoped)
        if os.path.exists(AUDIT_LOG_FILE):
            try:
                with open(AUDIT_LOG_FILE, "r", encoding="utf-8") as f:
                    logs = json.load(f)
                remaining_logs = []
                matched_owned_entry = False
                for item in logs:
                    if _audit_item_matches_target(item, clean_target):
                        if scoped and not _is_audit_item_owned_by(item, user_mobile=clean_mob, user_id=clean_uid):
                            remaining_logs.append(item)
                            continue
                        matched_owned_entry = True
                        deleted_any = True
                        for key_name in ("filename", "audit_export_filename", "audit_filename"):
                            val = str(item.get(key_name) or "").strip()
                            if val:
                                allowed_filenames.add(os.path.basename(val).lower())
                        continue
                    remaining_logs.append(item)
                if scoped and not matched_owned_entry:
                    return False
                if len(remaining_logs) != len(logs):
                    safe_atomic_write(AUDIT_LOG_FILE, json.dumps(remaining_logs, indent=2).encode("utf-8"))
            except Exception as ex:
                print(f"[Audit Snapshot] Failed to update audit log on delete: {ex}")
                if scoped:
                    return False
        elif scoped:
            return False

        # 2. Search and delete corresponding physical files
        search_dirs = [SNAPSHOTS_EXCEL_DIR, SNAPSHOTS_DIR, EXPORTS_DIR]
        for d in search_dirs:
            if not os.path.isdir(d):
                continue
            for fn in os.listdir(d):
                if not fn.lower().endswith(".xlsx"):
                    continue
                fn_low = fn.lower()
                tgt_low = clean_target.lower()
                if scoped:
                    matches = fn_low in allowed_filenames
                else:
                    matches = (fn_low == tgt_low) or (len(clean_target) >= 8 and clean_target in fn)
                if matches:
                    fp = os.path.join(d, fn)
                    try:
                        if os.path.isfile(fp):
                            os.remove(fp)
                            deleted_any = True
                    except Exception as ex:
                        print(f"[Audit Snapshot] Failed to remove file {fp}: {ex}")

        return deleted_any


def get_user_audit_history(
    user_mobile: str | None = None,
    limit: int = 100,
    user_id: str | None = None,
) -> list:
    """
    Reads export audit history strictly isolated for the given user's mobile number,
    enforcing throttled background retention cleanup and populating exact 49-column documents for UI display.
    Excludes any records whose Excel files were deleted from the backend.
    """
    schedule_purge_if_due(days=30)
    with _audit_lock:
        if not os.path.exists(AUDIT_LOG_FILE):
            return []
        try:
            with open(AUDIT_LOG_FILE, "r", encoding="utf-8") as f:
                logs = json.load(f)

            target_mobile = _clean_mobile(user_mobile) if user_mobile else ""
            if not target_mobile:
                return []
            user_logs = []
            available_files = []
            if os.path.isdir(SNAPSHOTS_EXCEL_DIR):
                available_files.extend([f for f in os.listdir(SNAPSHOTS_EXCEL_DIR) if f.lower().endswith(".xlsx")])
            if os.path.isdir(SNAPSHOTS_DIR):
                available_files.extend([f for f in os.listdir(SNAPSHOTS_DIR) if f.lower().endswith(".xlsx")])
            if os.path.isdir(EXPORTS_DIR):
                available_files.extend([f for f in os.listdir(EXPORTS_DIR) if f.lower().endswith(".xlsx")])

            available_lower = set(f.lower() for f in available_files)
            surviving_logs = []
            has_pruned_entries = False

            for item in logs:
                export_id = str(item.get("export_id") or "").strip()
                fn = str(item.get("filename") or "").strip()
                audit_file = str(item.get("audit_export_filename") or item.get("audit_filename") or "").strip()

                # Physical File Existence Check:
                # If an Excel file is deleted from the backend, it must NOT appear in History!
                file_exists_on_disk = False
                if audit_file and audit_file.lower() in available_lower:
                    file_exists_on_disk = True
                elif fn and fn.lower() in available_lower:
                    file_exists_on_disk = True
                elif export_id and any(export_id.lower() in af for af in available_lower):
                    file_exists_on_disk = True
                elif audit_file and resolve_snapshot_path(audit_file):
                    file_exists_on_disk = True
                elif fn and resolve_file_path(fn):
                    file_exists_on_disk = True

                if not file_exists_on_disk:
                    # File was deleted from the backend disk -> prune from history
                    has_pruned_entries = True
                    continue

                surviving_logs.append(item)

                # Strict User Isolation: user_id primary, mobile fallback when user_id absent, rejects conflicts
                if (target_mobile or user_id) and not _is_audit_item_owned_by(item, user_mobile=target_mobile, user_id=user_id):
                    continue

                if not item.get("filename"):
                    matched = None
                    for af in available_files:
                        if export_id and export_id in af and "AUDIT" not in af:
                            matched = af
                            break
                        elif item.get("total_lrs") and f"_{item['total_lrs']}LRs" in af and "AUDIT" not in af:
                            matched = af
                            break
                    item["filename"] = matched or f"USER_EXPORT_BNF_{export_id or 'file'}.xlsx"

                if not item.get("download_url") and item.get("filename"):
                    item["download_url"] = f"/api/download-export/{item['filename']}"

                if not item.get("audit_download_url") and audit_file:
                    item["audit_download_url"] = f"/api/download-audit-export/{audit_file}"

                if not item.get("user"):
                    item["user"] = item.get("exported_by") or item.get("user_name") or "Logistics User"

                if not item.get("lr_count"):
                    item["lr_count"] = item.get("total_lrs", 1)

                # Ensure documents list with 49-column data is populated for UI table
                if not item.get("documents"):
                    extracted = _extract_docs_from_xlsx(item.get("filename"))
                    item["documents"] = extracted if extracted else []

                user_logs.append(item)

            # Automatically synchronize AUDIT_LOG_FILE if orphaned/deleted entries were purged
            if has_pruned_entries and len(surviving_logs) != len(logs):
                try:
                    safe_atomic_write(AUDIT_LOG_FILE, json.dumps(surviving_logs, indent=2).encode("utf-8"))
                except Exception as e_prune:
                    print(f"[Audit Snapshot] Notice during history pruning: {e_prune}")

            return _strip_heavy_media(user_logs[:limit])
        except Exception:
            return []


def get_audit_history(limit: int = 100, user_mobile: str | None = None) -> list:
    """Reads export audit history, optionally isolated by user mobile."""
    return get_user_audit_history(user_mobile=user_mobile, limit=limit)


