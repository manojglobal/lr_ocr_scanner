"""
Dynamic Easy Way Bill API client, JWT session manager, and OCR enrichment helpers.

Read-only integration for Box N Freight (BNF) OCR to Excel backend.
Never logs or exposes credentials, bearer tokens, or raw API payloads.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import contextlib
import hashlib
import json
import os
import re
import threading
import time
import uuid
import weakref
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

import httpx

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SESSION_CACHE_PATH = os.path.join(BASE_DIR, "data", ".ewb_session_cache.json")

PLACEHOLDER_PASSWORDS = {
    "",
    "<actual_password_from_secure_environment>",
    "your_password_here",
    "changeme",
}

STATUS_MESSAGES: dict[str, str] = {
    "success": "E-Way Bill details fetched successfully",
    "partial_success": "E-Way Bill details partially updated",
    "verified": "E-Way Bill details verified",
    "not_found": "E-Way Bill not found",
    "missing_number": "E-Way Bill number not available",
    "invalid_number": "Invalid E-Way Bill number",
    "server_error": "E-Way Bill server error",
    "nic_error": "Could not retrieve E-Way Bill details from NIC",
    "cancelled_ewb": "This E-Way Bill is cancelled.",
    "network_error": "Unable to connect to E-Way Bill server",
    "timeout": "E-Way Bill request timed out",
    "auth_error": "E-Way Bill authentication failed",
    "access_denied": "E-Way Bill access denied",
    "rate_limited": "E-Way Bill rate limit reached",
    "organization_required": "Organization selection required",
    "gstin_required": "GSTIN selection required",
    "offline": "E-Way Bill lookup unavailable offline",
    "disabled": "E-Way Bill lookup disabled",
    "refresh_required": "E-Way Bill details require refresh",
    "pending": "Pending",
}

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z0-9]{13}$")
VEHICLE_NO_REGEX = re.compile(
    r"^(?:[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{3,4}|[A-Z]{3}\d{4}|(?:DF|TM|BP|NP)[A-Z0-9]{5,15})$"
)
TOKEN_EXPIRED_CODES = {"105", "106", "238"}
ACCESS_DENIED_CODES = {"111", "278", "358", "359", "360", "369", "370", "656"}
RATE_LIMIT_CODES = {"658"}
INVALID_EWB_CODES = {"301", "344", "395"}
CANCELLED_EWB_CODES = {"343"}
NIC_ERROR_CODES = {"357"}
CONFIRMED_NOT_FOUND_CODES = {"418", "604"}
CREDENTIAL_FAILURE_CODES = {"101", "102", "107", "108"}
IST_TZ = timezone(timedelta(hours=5, minutes=30))
_FALLBACK_ELIGIBLE_STATUSES = {"nic_error", "not_found", "server_error", "timeout", "network_error"}
CANONICAL_EMPTY_MARKERS = {"", "none", "null", "undefined", "nan", "n/a", "na", "nil", "-", "--"}


@dataclass(frozen=True)
class EasyWayBillConfig:
    enabled: bool
    base_url: str
    userid: str
    password: str
    timeout_seconds: float
    refresh_margin_seconds: int
    auth_cooldown_seconds: int
    max_auth_failures_before_cooldown: int = 3
    org_id_hint: str = ""
    gstin_hint: str = ""
    max_concurrent_requests: int = 12


def _parse_bool_env(val: str | None, default: bool = False) -> bool:
    if val is None:
        return default
    clean = str(val).strip().lower()
    if clean in ("1", "true", "yes", "on"):
        return True
    if clean in ("0", "false", "no", "off"):
        return False
    return default


def _parse_float_env(val: str | None, default: float, min_val: float = 1.0) -> float:
    try:
        parsed = float(str(val or "").strip())
        return parsed if parsed >= min_val else default
    except (TypeError, ValueError):
        return default


def _parse_int_env(val: str | None, default: int, min_val: int = 0) -> int:
    try:
        parsed = int(float(str(val or "").strip()))
        return parsed if parsed >= min_val else default
    except (TypeError, ValueError):
        return default


def load_ewaybill_config() -> EasyWayBillConfig:
    """Loads Easy Way Bill settings from environment variables dynamically."""
    base_url = os.getenv("EWAYBILL_BASE_URL", "https://api.easywaybill.in/ezewb/v1").strip().rstrip("/")
    if not base_url:
        base_url = "https://api.easywaybill.in/ezewb/v1"
    return EasyWayBillConfig(
        enabled=_parse_bool_env(os.getenv("EWAYBILL_ENABLED"), default=True),
        base_url=base_url,
        userid=os.getenv("EWAYBILL_USERID", "").strip(),
        password=os.getenv("EWAYBILL_PASSWORD", ""),
        timeout_seconds=_parse_float_env(os.getenv("EWAYBILL_TIMEOUT_SECONDS"), default=10.0, min_val=1.0),
        refresh_margin_seconds=_parse_int_env(os.getenv("EWAYBILL_REFRESH_MARGIN_SECONDS"), default=300, min_val=0),
        auth_cooldown_seconds=_parse_int_env(os.getenv("EWAYBILL_AUTH_COOLDOWN_SECONDS"), default=30, min_val=0),
        max_auth_failures_before_cooldown=3,
        org_id_hint=os.getenv("EWAYBILL_ORG_ID", "").strip(),
        gstin_hint=os.getenv("EWAYBILL_GSTIN", "").strip().upper(),
        max_concurrent_requests=_parse_int_env(os.getenv("EWAYBILL_MAX_CONCURRENT_REQUESTS"), default=12, min_val=1),
    )


def has_configured_credentials(config: EasyWayBillConfig) -> bool:
    """Checks that userid and non-placeholder password are available."""
    if not config.userid:
        return False
    pwd_clean = str(config.password or "").strip()
    if not pwd_clean or pwd_clean.lower() in PLACEHOLDER_PASSWORDS:
        return False
    return True


def build_enrichment_meta(
    status: str,
    *,
    ewaybill_no: str = "",
    updated_fields: list[str] | None = None,
    api_field_values: dict[str, str] | None = None,
    ocr_field_values: dict[str, str] | None = None,
    verification: dict[str, Any] | None = None,
    data_sources: list[str] | None = None,
    fallback_used: bool = False,
    validity_warning: str = "",
    has_expired: bool = False,
    has_cancelled: bool = False,
    ewaybill_items: list[dict[str, Any]] | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """Builds lightweight Easy Way Bill enrichment metadata for Web and Android."""
    safe_status = status if status in STATUS_MESSAGES else "server_error"
    return {
        "status": safe_status,
        "message": message or STATUS_MESSAGES[safe_status],
        "ewaybill_no": ewaybill_no,
        "updated_fields": list(updated_fields or []),
        "api_field_values": dict(api_field_values or {}),
        "ocr_field_values": dict(ocr_field_values or {}),
        "verification": dict(verification or {}),
        "data_sources": list(data_sources or []),
        "fallback_used": bool(fallback_used),
        "validity_warning": str(validity_warning or ""),
        "has_expired": bool(has_expired),
        "has_cancelled": bool(has_cancelled),
        "ewaybill_items": [dict(item) for item in (ewaybill_items or []) if isinstance(item, dict)],
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def decode_jwt_exp_utc(token: str) -> datetime | None:
    """
    Extracts the `exp` UTC timestamp from a JWT payload without verifying signatures.
    Used solely to schedule token renewal; never treated as authentication proof.
    """
    if not token or not isinstance(token, str):
        return None
    parts = token.strip().split(".")
    if len(parts) < 2:
        return None
    payload_b64 = parts[1]
    pad_len = (-len(payload_b64)) % 4
    if pad_len:
        payload_b64 += "=" * pad_len
    try:
        decoded = base64.urlsafe_b64decode(payload_b64.encode("ascii"))
        claims = json.loads(decoded.decode("utf-8"))
        exp_val = claims.get("exp")
        if exp_val is None:
            return None
        exp_ts = float(exp_val)
        if exp_ts <= 0:
            return None
        return datetime.fromtimestamp(exp_ts, tz=timezone.utc)
    except Exception:
        return None


def _is_empty_val(val: Any) -> bool:
    if val is None:
        return True
    return str(val).strip().lower() in CANONICAL_EMPTY_MARKERS


def _clean_text(val: Any) -> str:
    if _is_empty_val(val):
        return ""
    return re.sub(r"\s+", " ", str(val).strip())


def _clean_gstin(val: Any) -> str:
    if _is_empty_val(val):
        return ""
    cleaned = re.sub(r"\s+", "", str(val)).upper()
    if cleaned in ("URP", "UNREGISTERED"):
        return ""
    return cleaned if GSTIN_REGEX.match(cleaned) else ""


def _clean_location_place(val: Any) -> str:
    """Cleans an API place/city string (`fromPlace` / `toPlace`), rejecting empty/non-alphabetic/placeholder values."""
    cleaned = _clean_text(val)
    if not cleaned:
        return ""
    cleaned = cleaned.strip(" ,;:\t\r\n")
    cleaned = re.sub(r"^[-\s]+", "", cleaned).strip()
    if cleaned.endswith("-") and not cleaned.endswith(")-"):
        cleaned = cleaned.rstrip("-").strip()
    low = cleaned.lower()
    if low in CANONICAL_EMPTY_MARKERS or low in {"unknown", "not known", "not available", "na.", "nil."}:
        return ""
    if len(cleaned) < 2 or not re.search(r"[A-Za-z]", cleaned):
        return ""
    return cleaned


def _clean_vehicle_no(val: Any) -> str:
    if _is_empty_val(val):
        return ""
    cleaned = re.sub(r"[^A-Z0-9]", "", str(val).upper())
    if len(cleaned) < 6 or len(cleaned) > 16:
        return ""
    return cleaned if VEHICLE_NO_REGEX.match(cleaned) else ""


def extract_ewaybill_numbers(raw: Any) -> list[str]:
    """
    Safely extracts valid, deduplicated 12-digit E-Way Bill numbers in original order.
    Never truncates longer numbers and never guesses by slicing continuous >12-digit text.
    """
    if _is_empty_val(raw):
        return []
    text = str(raw).strip()
    result: list[str] = []
    seen: set[str] = set()
    parts = re.split(r"[,;\n/|&]+|\band\b", text, flags=re.IGNORECASE)
    for raw_part in parts:
        part = raw_part.strip()
        if not part:
            continue
        collapsed = re.sub(r"[\s\-]", "", part)
        if re.fullmatch(r"\d{12}", collapsed):
            if collapsed not in seen:
                seen.add(collapsed)
                result.append(collapsed)
            continue
        ws_tokens = [re.sub(r"\-", "", tok.strip()) for tok in part.split() if tok.strip()]
        if len(ws_tokens) > 1 and all(re.fullmatch(r"\d{6,}", tok) for tok in ws_tokens):
            for tok in ws_tokens:
                if re.fullmatch(r"\d{12}", tok) and tok not in seen:
                    seen.add(tok)
                    result.append(tok)
            continue
        for tok in ws_tokens:
            if re.fullmatch(r"\d{12}", tok) and tok not in seen:
                seen.add(tok)
                result.append(tok)
    return result


def normalize_ewaybill_no(raw: Any) -> tuple[str, str | None]:
    """
    Validates that the input represents a single exact 12-digit E-Way Bill number.

    Returns `(ewaybill_no, error_status)`:
      - `("", "missing_number")` when empty/absent
      - `("", "invalid_number")` when non-empty and not a single 12-digit number (including multiple numbers)
      - `(ewb_12_digits, None)` when valid
    """
    if _is_empty_val(raw):
        return "", "missing_number"
    text = str(raw).strip()
    matches = re.findall(r"(?<!\d)\d{12}(?!\d)", text)
    distinct: list[str] = []
    for m in matches:
        if m not in distinct:
            distinct.append(m)
    if len(distinct) > 1:
        return "", "invalid_number"

    digits_only = re.sub(r"[\s\-]", "", text)
    if re.fullmatch(r"\d{12}", digits_only):
        return digits_only, None
    return "", "invalid_number"


def _parse_api_date_ddmmyyyy(raw: Any, *, validate_ewb_range: bool = False) -> str:
    """Parses Easy Way Bill date/datetime strings into canonical `DD-MM-YYYY`."""
    if _is_empty_val(raw):
        return ""
    s = str(raw).strip()
    s_clean = re.sub(r"T\d{2}:.*$", "", s)
    s_clean = re.sub(r"\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp][Mm])?.*$", "", s_clean).strip()

    parsed: datetime | None = None
    m = re.match(r"^(\d{1,2})[\/\-\.](\d{1,2})[\/\-\.](\d{2,4})$", s_clean)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        try:
            parsed = datetime(y, mo, d)
        except ValueError:
            parsed = None
    if parsed is None:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%b-%Y", "%d-%b-%y", "%d %b %Y"):
            try:
                parsed = datetime.strptime(s_clean, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return ""
    if validate_ewb_range and (parsed.year < 2000 or parsed.year > 2100):
        return ""
    return parsed.strftime("%d-%m-%Y")


def _parse_api_datetime_sort_key(raw: Any) -> datetime:
    if _is_empty_val(raw):
        return datetime.min
    s = re.sub(r"\s+", " ", str(raw).strip())
    for fmt in (
        "%d/%m/%Y %I:%M:%S %p",
        "%d-%m-%Y %I:%M:%S %p",
        "%d/%m/%Y %H:%M:%S",
        "%d-%m-%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%d/%m/%Y",
        "%d-%m-%Y",
    ):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return datetime.min


def format_party_address(
    trade_name: Any,
    addr1: Any,
    addr2: Any,
    place: Any,
    pincode: Any,
) -> str:
    """
    Constructs clean Consignor/Consignee Name & Address from Easy Way Bill components.
    Avoids duplicates, null markers, and extra whitespace while preserving plot/building numbers.
    """
    raw_parts = [trade_name, addr1, addr2]
    cleaned_parts: list[str] = []
    seen_norm: set[str] = set()

    def _add_segment(segment: str) -> None:
        seg = re.sub(r"\s+", " ", segment).strip(" ,;-\t\r\n")
        if not seg or seg.lower() in CANONICAL_EMPTY_MARKERS:
            return
        seg = re.sub(r"\s*,\s*,+\s*", ", ", seg)
        norm = re.sub(r"[^a-z0-9]", "", seg.lower())
        if not norm or norm in seen_norm:
            return
        seen_norm.add(norm)
        cleaned_parts.append(seg)

    for p in raw_parts:
        if _is_empty_val(p):
            continue
        _add_segment(str(p))

    place_clean = _clean_text(place).strip(" ,;-")
    pin_clean = re.sub(r"\D", "", _clean_text(pincode))
    if len(pin_clean) != 6:
        pin_clean = _clean_text(pincode) if not _is_empty_val(pincode) else ""

    place_norm = re.sub(r"[^a-z0-9]", "", place_clean.lower()) if place_clean else ""
    place_already_in_parts = bool(place_norm and place_norm in seen_norm)

    if place_clean and pin_clean:
        if pin_clean in place_clean:
            if not place_already_in_parts:
                _add_segment(place_clean)
        elif place_already_in_parts and cleaned_parts:
            if pin_clean not in cleaned_parts[-1]:
                cleaned_parts[-1] = f"{cleaned_parts[-1]} - {pin_clean}"
        else:
            _add_segment(f"{place_clean} - {pin_clean}")
    elif place_clean and not place_already_in_parts:
        _add_segment(place_clean)
    elif pin_clean:
        joined_so_far = " ".join(cleaned_parts)
        if pin_clean not in joined_so_far:
            if cleaned_parts:
                cleaned_parts[-1] = f"{cleaned_parts[-1]} - {pin_clean}"
            else:
                cleaned_parts.append(pin_clean)

    return ", ".join(cleaned_parts)


def _extract_error_codes_and_message(payload: dict[str, Any] | None, fallback_text: str = "") -> tuple[list[str], str]:
    codes: list[str] = []
    messages: list[str] = []
    if isinstance(payload, dict):
        top_msg = str(payload.get("message") or "").strip()
        if top_msg:
            messages.append(top_msg)
        err_list = payload.get("errorList")
        if isinstance(err_list, list):
            for err in err_list:
                if isinstance(err, dict):
                    code = str(err.get("field") or err.get("errorCode") or err.get("code") or "").strip()
                    msg = str(err.get("message") or "").strip()
                    if code and code.lower() != "undefined":
                        codes.append(code)
                    if msg:
                        messages.append(msg)
                elif err is not None:
                    messages.append(str(err).strip())
    if fallback_text and not messages:
        messages.append(fallback_text.strip()[:200])
    return codes, " | ".join(m for m in messages if m)


def _classify_api_failure(
    http_status: int | None,
    payload: dict[str, Any] | None,
    raw_text: str = "",
    *,
    is_login: bool = False,
) -> tuple[str, bool]:
    """
    Maps Easy Way Bill HTTP / status=0 responses to `(status_code, is_token_expired)`.
    Never classifies generic server errors or unknown failures as `not_found`.
    """
    codes, combined_msg = _extract_error_codes_and_message(payload, raw_text)
    msg_low = combined_msg.lower()
    code_set = set(codes)

    if http_status == 401:
        return "auth_error", not is_login
    if http_status == 403:
        return "access_denied", False
    if http_status == 429:
        return "rate_limited", False
    if http_status is not None and http_status >= 500:
        return "server_error", False

    if (code_set & TOKEN_EXPIRED_CODES) or any(
        phrase in msg_low
        for phrase in ("invalid authentication token", "invalid auth token", "token expired", "invalid token")
    ):
        return "auth_error", not is_login

    if isinstance(payload, dict):
        resp_obj = payload.get("response")
        if isinstance(resp_obj, dict) and resp_obj.get("passwordexpired") is True:
            return "auth_error", False
        if isinstance(resp_obj, dict) and (resp_obj.get("mfaRequired") or resp_obj.get("otpRequired")):
            return "auth_error", False
    if (code_set & CREDENTIAL_FAILURE_CODES) or any(
        phrase in msg_low
        for phrase in (
            "wrong credentials",
            "invalid credentials",
            "password expired",
            "passwordexpired",
            "verify account",
            "sign up first",
            "mfa",
            "two-factor",
            "2fa",
            "otp required",
        )
    ):
        return "auth_error", False

    if (code_set & RATE_LIMIT_CODES) or "allowed number of requests has been exceeded" in msg_low or "rate limit" in msg_low:
        return "rate_limited", False

    if (code_set & ACCESS_DENIED_CODES) or any(
        phrase in msg_low
        for phrase in ("not authorized user", "not authorised", "access denied", "not assigned", "does not belongs to your state")
    ):
        return "access_denied", False

    if (code_set & CANCELLED_EWB_CODES) or any(
        phrase in msg_low
        for phrase in ("this e-way bill is cancelled", "this eway bill is cancelled", "e-way bill is cancelled", "eway bill is cancelled")
    ):
        return "cancelled_ewb", False

    if (code_set & INVALID_EWB_CODES) or any(
        phrase in msg_low
        for phrase in ("invalid eway bill number", "invalid e-way bill number", "eway bill number should be numeric")
    ):
        return "invalid_number", False

    if (code_set & NIC_ERROR_CODES) or "could not retrieve eway bill details" in msg_low:
        return "nic_error", False

    if (code_set & CONFIRMED_NOT_FOUND_CODES) or any(
        phrase in msg_low
        for phrase in ("no record found", "no data found", "eway bill not found", "e-way bill not found", "does not exist")
    ):
        return "not_found", False

    if http_status == 404 and "not found" in msg_low:
        return "not_found", False

    if is_login:
        return "auth_error", False

    return "server_error", False


def select_organization(
    orgs: list[dict[str, Any]],
    config: EasyWayBillConfig,
    context: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """
    Selects an authorized organization ID dynamically.
    Auto-selects when exactly one org exists; never blindly picks index 0 when multiple exist.
    """
    valid_orgs: list[dict[str, str]] = []
    for org in orgs or []:
        if not isinstance(org, dict):
            continue
        oid = org.get("orgId") if org.get("orgId") is not None else org.get("orgid")
        oid_str = str(oid).strip() if oid is not None else ""
        if not oid_str:
            continue
        valid_orgs.append({
            "orgId": oid_str,
            "orgname": str(org.get("orgname") or org.get("orgName") or "").strip(),
        })

    if not valid_orgs:
        return None, "organization_required"

    if len(valid_orgs) == 1:
        return valid_orgs[0]["orgId"], None

    ctx = context or {}
    preferred_id = str(ctx.get("org_id") or config.org_id_hint or "").strip()
    if preferred_id:
        for org in valid_orgs:
            if org["orgId"] == preferred_id:
                return org["orgId"], None

    preferred_name = str(ctx.get("org_name") or "").strip().lower()
    if preferred_name:
        matches = [
            org for org in valid_orgs
            if org["orgname"] and (
                org["orgname"].lower() == preferred_name
                or preferred_name in org["orgname"].lower()
                or org["orgname"].lower() in preferred_name
            )
        ]
        if len(matches) == 1:
            return matches[0]["orgId"], None

    return None, "organization_required"


def select_business_gstin(
    businesses: list[dict[str, Any]],
    config: EasyWayBillConfig,
    context: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """
    Selects an authorized registered GSTIN/Transporter ID dynamically from `getbusiness`.
    Auto-selects when exactly one business exists; never blindly picks index 0 when multiple exist.
    """
    valid_biz: list[dict[str, Any]] = []
    seen_gstn: set[str] = set()
    for b in businesses or []:
        if not isinstance(b, dict):
            continue
        gstn = re.sub(r"\s+", "", str(b.get("gstn") or b.get("gstin") or "")).upper()
        if not gstn or gstn in seen_gstn:
            continue
        seen_gstn.add(gstn)
        valid_biz.append({
            "gstn": gstn,
            "name": str(b.get("name") or "").strip(),
            "role": b.get("role"),
        })

    if not valid_biz:
        return None, "gstin_required"

    if len(valid_biz) == 1:
        return valid_biz[0]["gstn"], None

    ctx = context or {}
    preferred_gstin = re.sub(r"\s+", "", str(ctx.get("gstin") or config.gstin_hint or "")).upper()
    if preferred_gstin:
        for b in valid_biz:
            if b["gstn"] == preferred_gstin:
                return b["gstn"], None

    candidate_gstins = {
        re.sub(r"\s+", "", str(v)).upper()
        for v in (
            ctx.get("transporter_gstin"),
            ctx.get("cngrgstno *"),
            ctx.get("cngrgstno"),
            ctx.get("cngegstno *"),
            ctx.get("cngegstno"),
        )
        if not _is_empty_val(v)
    }
    if candidate_gstins:
        gstin_matches = [b for b in valid_biz if b["gstn"] in candidate_gstins]
        if len(gstin_matches) == 1:
            return gstin_matches[0]["gstn"], None

    name_hints = [
        str(v).strip().lower()
        for v in (ctx.get("company_name"), ctx.get("Customer Name *"), ctx.get("cngr *"))
        if not _is_empty_val(v)
    ]
    for hint in name_hints:
        name_matches = [
            b for b in valid_biz
            if b["name"] and (b["name"].lower() in hint or hint in b["name"].lower())
        ]
        if len(name_matches) == 1:
            return name_matches[0]["gstn"], None

    return None, "gstin_required"


async def init_login(
    client: httpx.AsyncClient,
    config: EasyWayBillConfig,
) -> dict[str, Any]:
    """API 1: POST /auth/initlogin -> returns initial token and authorized organizations."""
    url = f"{config.base_url}/auth/initlogin"
    t0 = time.monotonic()
    print(f"[EasyWayBill] Calling API 1: POST {url}")
    try:
        resp = await client.post(
            url,
            headers={"Content-Type": "application/json"},
            json={"userid": config.userid, "password": config.password},
            timeout=config.timeout_seconds,
        )
    except httpx.TimeoutException:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(f"[EasyWayBill] API 1 timeout on /auth/initlogin (time={elapsed_ms}ms)")
        return {"ok": False, "status": "timeout"}
    except httpx.RequestError as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(f"[EasyWayBill] API 1 network error on /auth/initlogin: {type(exc).__name__} (time={elapsed_ms}ms)")
        return {"ok": False, "status": "network_error"}

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    try:
        payload = resp.json()
    except Exception:
        status, _ = _classify_api_failure(resp.status_code, None, resp.text, is_login=True)
        print(f"[EasyWayBill] API 1 invalid JSON (http={resp.status_code}, time={elapsed_ms}ms) -> {status}")
        return {"ok": False, "status": status}

    if not isinstance(payload, dict):
        return {"ok": False, "status": "server_error"}

    if resp.status_code >= 400 or payload.get("status") != 1:
        status, _ = _classify_api_failure(resp.status_code, payload, resp.text, is_login=True)
        codes, msg = _extract_error_codes_and_message(payload)
        print(f"[EasyWayBill] API 1 failed (http={resp.status_code}, api_status={payload.get('status')}, codes={codes}, time={elapsed_ms}ms, msg={msg!r}) -> {status}")
        return {"ok": False, "status": status}

    inner = payload.get("response")
    if not isinstance(inner, dict):
        return {"ok": False, "status": "auth_error"}

    if inner.get("passwordexpired") is True:
        print("[EasyWayBill] API 1 reported password expired")
        return {"ok": False, "status": "auth_error"}
    if inner.get("mfaRequired") or inner.get("otpRequired"):
        print("[EasyWayBill] API 1 requires MFA/OTP")
        return {"ok": False, "status": "auth_error"}

    token = str(inner.get("token") or "").strip()
    orgs = inner.get("orgs")
    if not token:
        print("[EasyWayBill] API 1 returned empty initial token")
        return {"ok": False, "status": "auth_error"}
    if not isinstance(orgs, list) or len(orgs) == 0:
        print("[EasyWayBill] API 1 returned empty organizations list")
        return {"ok": False, "status": "organization_required"}

    print(f"[EasyWayBill] API 1 OK (http={resp.status_code}, api_status=1, orgs_count={len(orgs)}, time={elapsed_ms}ms)")
    return {"ok": True, "token": token, "orgs": orgs}


async def complete_login(
    client: httpx.AsyncClient,
    config: EasyWayBillConfig,
    initial_token: str,
    org_id: str,
) -> dict[str, Any]:
    """API 2: POST /auth/completelogin -> exchanges initial token + lowercase orgid for final JWT."""
    url = f"{config.base_url}/auth/completelogin"
    t0 = time.monotonic()
    print(f"[EasyWayBill] Calling API 2: POST {url} (orgid={org_id})")
    try:
        resp = await client.post(
            url,
            headers={"Content-Type": "application/json"},
            json={"token": initial_token, "orgid": str(org_id)},
            timeout=config.timeout_seconds,
        )
    except httpx.TimeoutException:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(f"[EasyWayBill] API 2 timeout on /auth/completelogin (time={elapsed_ms}ms)")
        return {"ok": False, "status": "timeout"}
    except httpx.RequestError as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(f"[EasyWayBill] API 2 network error on /auth/completelogin: {type(exc).__name__} (time={elapsed_ms}ms)")
        return {"ok": False, "status": "network_error"}

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    try:
        payload = resp.json()
    except Exception:
        status, _ = _classify_api_failure(resp.status_code, None, resp.text, is_login=True)
        print(f"[EasyWayBill] API 2 invalid JSON (http={resp.status_code}, time={elapsed_ms}ms) -> {status}")
        return {"ok": False, "status": status}

    if not isinstance(payload, dict):
        return {"ok": False, "status": "server_error"}

    if resp.status_code >= 400 or payload.get("status") != 1:
        status, _ = _classify_api_failure(resp.status_code, payload, resp.text, is_login=True)
        codes, msg = _extract_error_codes_and_message(payload)
        print(f"[EasyWayBill] API 2 failed (http={resp.status_code}, api_status={payload.get('status')}, codes={codes}, time={elapsed_ms}ms, msg={msg!r}) -> {status}")
        return {"ok": False, "status": status}

    inner = payload.get("response")
    if not isinstance(inner, dict):
        return {"ok": False, "status": "auth_error"}
    if inner.get("passwordexpired") is True:
        print("[EasyWayBill] API 2 reported password expired")
        return {"ok": False, "status": "auth_error"}

    final_token = str(inner.get("token") or "").strip()
    if not final_token:
        print("[EasyWayBill] API 2 returned empty final token")
        return {"ok": False, "status": "auth_error"}

    expires_at = decode_jwt_exp_utc(final_token)
    exp_str = expires_at.isoformat(timespec="seconds") if expires_at else "unknown"
    print(f"[EasyWayBill] API 2 OK (http={resp.status_code}, api_status=1, exp_utc={exp_str}, time={elapsed_ms}ms)")
    return {"ok": True, "token": final_token, "expires_at": expires_at}


async def get_registered_businesses(
    client: httpx.AsyncClient,
    config: EasyWayBillConfig,
    final_token: str,
) -> dict[str, Any]:
    """API 3: GET /org/getbusiness -> fetches registered GSTIN/Transporter records."""
    url = f"{config.base_url}/org/getbusiness"
    t0 = time.monotonic()
    print(f"[EasyWayBill] Calling API 3: GET {url}")
    try:
        resp = await client.get(
            url,
            headers={
                "Authorization": f"Bearer {final_token}",
                "Content-Type": "application/json",
            },
            timeout=config.timeout_seconds,
        )
    except httpx.TimeoutException:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(f"[EasyWayBill] API 3 timeout on /org/getbusiness (time={elapsed_ms}ms)")
        return {"ok": False, "status": "timeout"}
    except httpx.RequestError as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(f"[EasyWayBill] API 3 network error on /org/getbusiness: {type(exc).__name__} (time={elapsed_ms}ms)")
        return {"ok": False, "status": "network_error"}

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    try:
        payload = resp.json()
    except Exception:
        status, _ = _classify_api_failure(resp.status_code, None, resp.text, is_login=False)
        print(f"[EasyWayBill] API 3 invalid JSON (http={resp.status_code}, time={elapsed_ms}ms) -> {status}")
        return {"ok": False, "status": status}

    if not isinstance(payload, dict):
        return {"ok": False, "status": "server_error"}

    if resp.status_code >= 400 or payload.get("status") != 1:
        status, _ = _classify_api_failure(resp.status_code, payload, resp.text, is_login=False)
        codes, msg = _extract_error_codes_and_message(payload)
        print(f"[EasyWayBill] API 3 failed (http={resp.status_code}, api_status={payload.get('status')}, codes={codes}, time={elapsed_ms}ms, msg={msg!r}) -> {status}")
        return {"ok": False, "status": status}

    businesses = payload.get("response")
    if not isinstance(businesses, list):
        return {"ok": False, "status": "gstin_required"}
    print(f"[EasyWayBill] API 3 OK (http={resp.status_code}, api_status=1, businesses_count={len(businesses)}, time={elapsed_ms}ms)")
    return {"ok": True, "businesses": businesses}


class EasyWayBillSessionManager:
    """
    Thread-safe, async-safe, optional multi-worker session manager for Easy Way Bill API.
    Caches `{token, org_id, gstin, expires_at}` and renews proactively using UTC JWT `exp`.
    Enforces a bounded cooldown (default 30s) after 3 consecutive authentication failures.
    """

    def __init__(self, cache_path: str | None = DEFAULT_SESSION_CACHE_PATH):
        self._cache_path = cache_path
        self._sync_lock = threading.RLock()
        self._loop_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
        self._session: dict[str, Any] | None = None
        self._session_cache_key: str | None = None
        self._consecutive_auth_failures: int = 0
        self._auth_cooldown_until: datetime | None = None
        self._last_cooldown_status: str = "auth_error"

    def _get_async_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._sync_lock:
            lock = self._loop_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._loop_locks[loop] = lock
            return lock

    @staticmethod
    def _build_cache_key(config: EasyWayBillConfig) -> str:
        raw = f"{config.base_url}|{config.userid}|{config.org_id_hint}|{config.gstin_hint}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _is_session_usable(
        self,
        session: dict[str, Any] | None,
        config: EasyWayBillConfig,
        now_utc: datetime | None = None,
    ) -> bool:
        if not session or not session.get("token") or not session.get("org_id") or not session.get("gstin"):
            return False
        exp = session.get("expires_at")
        if exp is None:
            return True
        if isinstance(exp, str):
            try:
                exp = datetime.fromisoformat(exp)
            except ValueError:
                return False
        if not isinstance(exp, datetime):
            return False
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        now = now_utc or datetime.now(timezone.utc)
        margin = timedelta(seconds=max(0, config.refresh_margin_seconds))
        return now + margin < exp

    def _load_shared_cache(self, cache_key: str) -> dict[str, Any] | None:
        if not self._cache_path or not os.path.isfile(self._cache_path):
            return None
        try:
            with open(self._cache_path, "r", encoding="utf-8") as f:
                if fcntl is not None:
                    fcntl.flock(f.fileno(), fcntl.LOCK_SH)
                try:
                    all_data = json.load(f)
                finally:
                    if fcntl is not None:
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            if isinstance(all_data, dict):
                entry = all_data.get(cache_key)
                if isinstance(entry, dict):
                    exp_raw = entry.get("expires_at")
                    exp_dt = datetime.fromisoformat(exp_raw) if isinstance(exp_raw, str) and exp_raw else None
                    return {
                        "token": entry.get("token"),
                        "org_id": entry.get("org_id"),
                        "gstin": entry.get("gstin"),
                        "expires_at": exp_dt,
                    }
        except Exception:
            return None
        return None

    def _save_shared_cache(self, cache_key: str, session: dict[str, Any] | None) -> None:
        if not self._cache_path:
            return
        try:
            os.makedirs(os.path.dirname(self._cache_path), exist_ok=True)
            all_data: dict[str, Any] = {}
            if os.path.isfile(self._cache_path):
                try:
                    with open(self._cache_path, "r", encoding="utf-8") as rf:
                        loaded = json.load(rf)
                        if isinstance(loaded, dict):
                            all_data = loaded
                except Exception:
                    all_data = {}
            if session is None:
                all_data.pop(cache_key, None)
            else:
                exp = session.get("expires_at")
                all_data[cache_key] = {
                    "token": session.get("token"),
                    "org_id": session.get("org_id"),
                    "gstin": session.get("gstin"),
                    "expires_at": exp.astimezone(timezone.utc).isoformat() if isinstance(exp, datetime) else None,
                }
            tmp_path = f"{self._cache_path}.{uuid.uuid4().hex}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as wf:
                if fcntl is not None:
                    fcntl.flock(wf.fileno(), fcntl.LOCK_EX)
                try:
                    json.dump(all_data, wf, indent=2)
                    wf.flush()
                    os.fsync(wf.fileno())
                finally:
                    if fcntl is not None:
                        fcntl.flock(wf.fileno(), fcntl.LOCK_UN)
            try:
                os.chmod(tmp_path, 0o600)
            except Exception:
                pass
            os.replace(tmp_path, self._cache_path)
        except Exception:
            pass

    def clear_session(self, config: EasyWayBillConfig | None = None) -> None:
        with self._sync_lock:
            self._session = None
            cache_key = self._build_cache_key(config) if config else self._session_cache_key
            self._session_cache_key = None
            if cache_key:
                self._save_shared_cache(cache_key, None)

    def invalidate_session_if_matching(self, failed_token: str, config: EasyWayBillConfig) -> bool:
        """
        Invalidates the cached session ONLY if it still holds `failed_token`.
        Prevents an older request's rejected token from clearing a newly renewed token.
        """
        if not failed_token:
            return False
        cache_key = self._build_cache_key(config)
        with self._sync_lock:
            current_tok = (self._session or {}).get("token")
            if current_tok and current_tok != failed_token:
                return False
            if current_tok == failed_token:
                self._session = None
            shared = self._load_shared_cache(cache_key)
            if shared and shared.get("token") == failed_token:
                self._save_shared_cache(cache_key, None)
            elif not current_tok:
                if shared and shared.get("token") and shared.get("token") != failed_token:
                    self._session = shared
                    self._session_cache_key = cache_key
                    return False
            return True

    def _record_auth_failure(self, status: str, config: EasyWayBillConfig) -> None:
        with self._sync_lock:
            self._consecutive_auth_failures += 1
            if (
                config.auth_cooldown_seconds > 0
                and self._consecutive_auth_failures >= config.max_auth_failures_before_cooldown
            ):
                self._auth_cooldown_until = datetime.now(timezone.utc) + timedelta(
                    seconds=config.auth_cooldown_seconds
                )
                self._last_cooldown_status = status

    def _reset_auth_failures(self) -> None:
        with self._sync_lock:
            self._consecutive_auth_failures = 0
            self._auth_cooldown_until = None

    async def get_valid_session(
        self,
        config: EasyWayBillConfig,
        *,
        client: httpx.AsyncClient,
        context: dict[str, Any] | None = None,
        force_refresh: bool = False,
        rejected_token: str | None = None,
    ) -> dict[str, Any]:
        """
        Returns a valid cached `{token, org_id, gstin, expires_at}` session or runs
        API 1 -> API 2 -> API 3 under an async concurrency lock.
        """
        cache_key = self._build_cache_key(config)
        now_utc = datetime.now(timezone.utc)

        if not force_refresh:
            with self._sync_lock:
                if self._session_cache_key == cache_key and self._is_session_usable(self._session, config, now_utc):
                    print(f"[EasyWayBill] Reusing in-memory session (org_id={self._session.get('org_id')}, gstin={self._session.get('gstin')})")
                    return {"ok": True, "session": dict(self._session)}
                shared = self._load_shared_cache(cache_key)
                if self._is_session_usable(shared, config, now_utc):
                    self._session = shared
                    self._session_cache_key = cache_key
                    print(f"[EasyWayBill] Reusing shared cached session (org_id={shared.get('org_id')}, gstin={shared.get('gstin')})")
                    return {"ok": True, "session": dict(shared)}

        async_lock = self._get_async_lock()
        async with async_lock:
            now_utc = datetime.now(timezone.utc)
            with self._sync_lock:
                if force_refresh and rejected_token:
                    self.invalidate_session_if_matching(rejected_token, config)
                elif force_refresh and not rejected_token:
                    self.clear_session(config)

                if self._session_cache_key == cache_key and self._is_session_usable(self._session, config, now_utc):
                    return {"ok": True, "session": dict(self._session)}
                shared = self._load_shared_cache(cache_key)
                if self._is_session_usable(shared, config, now_utc):
                    self._session = shared
                    self._session_cache_key = cache_key
                    return {"ok": True, "session": dict(shared)}

                if self._auth_cooldown_until is not None:
                    if now_utc < self._auth_cooldown_until:
                        rem = int((self._auth_cooldown_until - now_utc).total_seconds())
                        print(f"[EasyWayBill] Auth cooldown active ({rem}s remaining) -> skipping login")
                        return {"ok": False, "status": self._last_cooldown_status}
                    self._auth_cooldown_until = None
                    self._consecutive_auth_failures = 0

            init_res = await init_login(client, config)
            if not init_res.get("ok"):
                err_status = init_res.get("status", "auth_error")
                if err_status in ("auth_error", "access_denied", "organization_required", "server_error"):
                    self._record_auth_failure(err_status, config)
                return {"ok": False, "status": err_status}

            org_id, org_err = select_organization(init_res["orgs"], config, context=context)
            if not org_id:
                self._record_auth_failure(org_err or "organization_required", config)
                return {"ok": False, "status": org_err or "organization_required"}

            comp_res = await complete_login(client, config, init_res["token"], org_id)
            if not comp_res.get("ok"):
                err_status = comp_res.get("status", "auth_error")
                if err_status in ("auth_error", "access_denied", "server_error"):
                    self._record_auth_failure(err_status, config)
                return {"ok": False, "status": err_status}

            final_token = comp_res["token"]
            expires_at = comp_res.get("expires_at")

            biz_res = await get_registered_businesses(client, config, final_token)
            if not biz_res.get("ok"):
                err_status = biz_res.get("status", "server_error")
                if err_status in ("auth_error", "access_denied", "gstin_required", "server_error"):
                    self._record_auth_failure(err_status, config)
                return {"ok": False, "status": err_status}

            gstin, gstin_err = select_business_gstin(biz_res["businesses"], config, context=context)
            if not gstin:
                return {"ok": False, "status": gstin_err or "gstin_required"}

            new_session = {
                "token": final_token,
                "org_id": org_id,
                "gstin": gstin,
                "expires_at": expires_at,
            }
            with self._sync_lock:
                self._session = new_session
                self._session_cache_key = cache_key
                self._reset_auth_failures()
                self._save_shared_cache(cache_key, new_session)

            return {"ok": True, "session": dict(new_session)}


_DEFAULT_SESSION_MANAGER = EasyWayBillSessionManager()
_EWB_SEMAPHORE_LOCK = threading.RLock()
_EWB_SEMAPHORES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[int, "RoundRobinSemaphore"]] = (
    weakref.WeakKeyDictionary()
)


class RoundRobinSemaphore:
    """
    Async concurrency limiter (default 12 slots) with fair round-robin turn-taking
    across users / LR jobs so one large multi-EWB upload cannot block other users.
    """

    def __init__(self, value: int = 12):
        if value < 1:
            raise ValueError("Semaphore initial value must be >= 1")
        self._capacity = int(value)
        self._value = int(value)
        self._rr_keys: collections.deque[str] = collections.deque()
        self._waiters: dict[str, collections.deque[asyncio.Future[None]]] = {}

    @property
    def capacity(self) -> int:
        return self._capacity

    def _has_live_waiters(self) -> bool:
        for q in self._waiters.values():
            for fut in q:
                if not fut.done():
                    return True
        return False

    async def acquire_for(self, key: str | None = None) -> bool:
        tenant = str(key or "default").strip() or "default"
        if self._value > 0 and not self._has_live_waiters():
            self._value -= 1
            return True

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        q = self._waiters.get(tenant)
        if q is None:
            q = collections.deque()
            self._waiters[tenant] = q
            self._rr_keys.append(tenant)
        elif tenant not in self._rr_keys:
            self._rr_keys.append(tenant)
        q.append(fut)

        try:
            await fut
            return True
        except BaseException:
            if fut.done() and not fut.cancelled():
                self.release()
            else:
                try:
                    q.remove(fut)
                except ValueError:
                    pass
                if not q and self._waiters.get(tenant) is q:
                    self._waiters.pop(tenant, None)
                    try:
                        self._rr_keys.remove(tenant)
                    except ValueError:
                        pass
            raise

    def release(self) -> None:
        while self._rr_keys:
            tenant = self._rr_keys.popleft()
            q = self._waiters.get(tenant)
            if not q:
                self._waiters.pop(tenant, None)
                continue
            granted = False
            while q:
                fut = q.popleft()
                if not fut.done():
                    fut.set_result(None)
                    granted = True
                    break
            if q:
                self._rr_keys.append(tenant)
            else:
                self._waiters.pop(tenant, None)
            if granted:
                return
        self._value += 1

    async def acquire(self) -> bool:
        return await self.acquire_for("default")

    async def __aenter__(self) -> "RoundRobinSemaphore":
        await self.acquire_for("default")
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()

    @contextlib.asynccontextmanager
    async def slot(self, key: str | None = None):
        await self.acquire_for(key)
        try:
            yield self
        finally:
            self.release()


@contextlib.asynccontextmanager
async def _acquire_ewb_slot(sem: Any, key: str | None = None):
    if hasattr(sem, "slot"):
        async with sem.slot(key):
            yield
    else:
        async with sem:
            yield


def get_default_session_manager() -> EasyWayBillSessionManager:
    return _DEFAULT_SESSION_MANAGER


def get_ewb_request_semaphore(max_concurrent: int = 12) -> RoundRobinSemaphore:
    """
    Returns a process-wide RoundRobinSemaphore (bound to the running event loop)
    capping simultaneous Easy Way Bill API requests at `max_concurrent` (default 12)
    with fair round-robin scheduling across users / LR batches.
    """
    limit = max(1, int(max_concurrent or 12))
    loop = asyncio.get_running_loop()
    with _EWB_SEMAPHORE_LOCK:
        entry = _EWB_SEMAPHORES.get(loop)
        if entry is None or entry[0] != limit:
            sem = RoundRobinSemaphore(limit)
            _EWB_SEMAPHORES[loop] = (limit, sem)
            return sem
        return entry[1]


def _sanitize_ewb_response_payload(raw_resp: dict[str, Any]) -> dict[str, Any]:
    """
    Extracts only required read-only shipment fields from Easy Way Bill `response`.
    Never preserves qrCode, barcode, or full vehicle movement history blobs.
    """
    raw_vehicles = raw_resp.get("vehicleDetails")
    vehicle_candidates: list[dict[str, Any]] = []
    if isinstance(raw_vehicles, list):
        for v in raw_vehicles:
            if not isinstance(v, dict):
                continue
            vehicle_candidates.append({
                "vehicleNo": v.get("vehicleNo"),
                "transMode": str(v.get("transMode") or "").strip(),
                "reasonCode": str(v.get("reasonCode") or "").strip(),
                "reasonRem": _clean_text(v.get("reasonRem")),
                "enteredDate": v.get("enteredDate"),
                "canceled": bool(v.get("canceled", False)),
            })

    return {
        "ewbNo": str(raw_resp.get("ewbNo") or "").strip(),
        "ewbDate": raw_resp.get("ewbDate") or raw_resp.get("ewayBillDate"),
        "ewayBillDate": raw_resp.get("ewayBillDate"),
        "validUpto": raw_resp.get("validUpto"),
        "status": _clean_text(raw_resp.get("status")).upper(),
        "rejectStatus": _clean_text(raw_resp.get("rejectStatus")).upper(),
        "docType": str(raw_resp.get("docType") or "").strip().upper(),
        "docNo": _clean_text(raw_resp.get("docNo")),
        "docDate": raw_resp.get("docDate"),
        "fromGstin": _clean_text(raw_resp.get("fromGstin")),
        "fromTrdName": raw_resp.get("fromTrdName"),
        "fromAddr1": raw_resp.get("fromAddr1"),
        "fromAddr2": raw_resp.get("fromAddr2"),
        "fromPlace": raw_resp.get("fromPlace"),
        "fromPincode": raw_resp.get("fromPincode"),
        "toGstin": _clean_text(raw_resp.get("toGstin")),
        "toTrdName": raw_resp.get("toTrdName"),
        "shipToTradeName": raw_resp.get("shipToTradeName"),
        "toAddr1": raw_resp.get("toAddr1"),
        "toAddr2": raw_resp.get("toAddr2"),
        "toPlace": raw_resp.get("toPlace"),
        "toPincode": raw_resp.get("toPincode"),
        "transMode": str(raw_resp.get("transMode") or "").strip(),
        "vehicleNo": raw_resp.get("vehicleNo"),
        "vehicleDetails": vehicle_candidates,
        "optForMultivehicle": bool(raw_resp.get("optForMultivehicle", False)),
        "totalValue": raw_resp.get("totalValue"),
        "totInvValue": raw_resp.get("totInvValue"),
    }


def _parse_retry_after_seconds(resp: httpx.Response | None) -> int | None:
    if resp is None:
        return None
    raw = str(resp.headers.get("Retry-After") or resp.headers.get("retry-after") or "").strip()
    if not raw:
        return None
    try:
        secs = int(float(raw))
        return secs if secs > 0 else None
    except (TypeError, ValueError):
        return None


async def _call_ewb_data_once(
    client: httpx.AsyncClient,
    config: EasyWayBillConfig,
    ewb_no: str,
    gstin: str,
    token: str,
    *,
    endpoint_path: str = "ewb/refreshEwb",
    role: str = "primary",
) -> dict[str, Any]:
    clean_ep = str(endpoint_path or "ewb/refreshEwb").strip().lstrip("/")
    url = f"{config.base_url}/{clean_ep}"
    t0 = time.monotonic()
    print(f"[EasyWayBill] [{role}] Calling API 4: GET {url}?ewbNo={ewb_no}&gstin={gstin}")
    try:
        resp = await client.get(
            url,
            params={"ewbNo": ewb_no, "gstin": gstin},
            headers={"Authorization": f"Bearer {token}"},
            timeout=config.timeout_seconds,
        )
    except httpx.TimeoutException:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(f"[EasyWayBill] [{role}] /{clean_ep} timeout for ewbNo={ewb_no} (time={elapsed_ms}ms)")
        return {"ok": False, "status": "timeout", "token_expired": False, "error_codes": [], "retry_after_seconds": None}
    except httpx.RequestError as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(f"[EasyWayBill] [{role}] /{clean_ep} network error for ewbNo={ewb_no}: {type(exc).__name__} (time={elapsed_ms}ms)")
        return {"ok": False, "status": "network_error", "token_expired": False, "error_codes": [], "retry_after_seconds": None}

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    retry_after = _parse_retry_after_seconds(resp)
    try:
        payload = resp.json()
    except Exception:
        status, tok_exp = _classify_api_failure(resp.status_code, None, resp.text, is_login=False)
        print(f"[EasyWayBill] [{role}] /{clean_ep} invalid JSON (http={resp.status_code}, time={elapsed_ms}ms) -> {status}")
        return {"ok": False, "status": status, "token_expired": tok_exp, "error_codes": [], "retry_after_seconds": retry_after}

    if not isinstance(payload, dict):
        return {"ok": False, "status": "server_error", "token_expired": False, "error_codes": [], "retry_after_seconds": retry_after}

    if resp.status_code >= 400 or payload.get("status") != 1:
        status, tok_exp = _classify_api_failure(resp.status_code, payload, resp.text, is_login=False)
        codes, msg = _extract_error_codes_and_message(payload)
        print(
            f"[EasyWayBill] [{role}] /{clean_ep} failed (ewbNo={ewb_no}, http={resp.status_code}, "
            f"api_status={payload.get('status')}, codes={codes}, retry_after={retry_after}, time={elapsed_ms}ms, msg={msg!r}) -> {status}"
        )
        return {
            "ok": False,
            "status": status,
            "token_expired": tok_exp,
            "error_codes": codes,
            "retry_after_seconds": retry_after,
        }

    inner = payload.get("response")
    if not isinstance(inner, dict):
        return {"ok": False, "status": "server_error", "token_expired": False, "error_codes": [], "retry_after_seconds": retry_after}

    sanitized = _sanitize_ewb_response_payload(inner)
    returned_ewb = re.sub(r"\D", "", sanitized.get("ewbNo") or "")
    if returned_ewb != ewb_no:
        print(f"[EasyWayBill] [{role}] /{clean_ep} ewbNo mismatch: requested={ewb_no}, returned={returned_ewb} (time={elapsed_ms}ms)")
        return {"ok": False, "status": "server_error", "token_expired": False, "error_codes": [], "retry_after_seconds": None}

    print(
        f"[EasyWayBill] [{role}] /{clean_ep} OK (http={resp.status_code}, api_status=1, ewbNo={ewb_no}, "
        f"doc_status={sanitized.get('status') or 'N/A'}, time={elapsed_ms}ms)"
    )
    return {"ok": True, "ewb_data": sanitized, "error_codes": []}


async def fetch_ewaybill_details(
    ewb_no: str,
    *,
    config: EasyWayBillConfig | None = None,
    session_manager: EasyWayBillSessionManager | None = None,
    client: httpx.AsyncClient | None = None,
    context: dict[str, Any] | None = None,
    semaphore: asyncio.Semaphore | RoundRobinSemaphore | None = None,
    round_robin_key: str | None = None,
) -> dict[str, Any]:
    """
    Fetches E-Way Bill details using primary `GET /ewb/refreshEwb` (live NIC data),
    renews authentication at most once on expired/invalid tokens, and falls back at most once
    to `GET /ewb/data` ONLY on eligible upstream retrieval failures.
    Respects the shared fair round-robin concurrency semaphore (default 12) for every HTTP call.
    """
    cfg = config or load_ewaybill_config()
    if not cfg.enabled:
        return {"ok": False, "status": "disabled"}
    if not has_configured_credentials(cfg):
        return {"ok": False, "status": "auth_error"}

    normalized_ewb, ewb_err = normalize_ewaybill_no(ewb_no)
    if ewb_err == "missing_number":
        return {"ok": False, "status": "missing_number"}
    if ewb_err == "invalid_number":
        return {"ok": False, "status": "invalid_number"}

    mgr = session_manager or _DEFAULT_SESSION_MANAGER
    sem = semaphore or get_ewb_request_semaphore(cfg.max_concurrent_requests)
    owns_client = client is None
    http_client = client or httpx.AsyncClient()
    try:
        sess_res = await mgr.get_valid_session(cfg, client=http_client, context=context)
        if not sess_res.get("ok"):
            return {"ok": False, "status": sess_res.get("status", "auth_error")}

        active_sess = sess_res["session"]
        async with _acquire_ewb_slot(sem, round_robin_key):
            first_res = await _call_ewb_data_once(
                http_client,
                cfg,
                normalized_ewb,
                active_sess["gstin"],
                active_sess["token"],
                endpoint_path="ewb/refreshEwb",
                role="primary",
            )
        if first_res.get("ok"):
            return {**first_res, "data_source": "live_nic", "fallback_used": False}

        primary_res = first_res
        if first_res.get("token_expired"):
            print(f"[EasyWayBill] Auth renewal triggered for ewbNo={normalized_ewb} (token expired/invalid)")
            refresh_res = await mgr.get_valid_session(
                cfg,
                client=http_client,
                context=context,
                force_refresh=True,
                rejected_token=active_sess["token"],
            )
            if not refresh_res.get("ok"):
                return {"ok": False, "status": refresh_res.get("status", "auth_error"), "fallback_used": False}

            active_sess = refresh_res["session"]
            async with _acquire_ewb_slot(sem, round_robin_key):
                second_res = await _call_ewb_data_once(
                    http_client,
                    cfg,
                    normalized_ewb,
                    active_sess["gstin"],
                    active_sess["token"],
                    endpoint_path="ewb/refreshEwb",
                    role="primary",
                )
            if second_res.get("ok"):
                return {**second_res, "data_source": "live_nic", "fallback_used": False}
            if second_res.get("token_expired"):
                return {"ok": False, "status": "auth_error", "fallback_used": False}
            primary_res = second_res

        primary_status = str(primary_res.get("status") or "server_error")
        if primary_status not in _FALLBACK_ELIGIBLE_STATUSES:
            return {
                "ok": False,
                "status": primary_status,
                "error_codes": list(primary_res.get("error_codes") or []),
                "retry_after_seconds": primary_res.get("retry_after_seconds"),
                "fallback_used": False,
            }

        print(f"[EasyWayBill] Primary /ewb/refreshEwb failed with {primary_status} for ewbNo={normalized_ewb}; invoking fallback /ewb/data once")
        async with _acquire_ewb_slot(sem, round_robin_key):
            fallback_res = await _call_ewb_data_once(
                http_client,
                cfg,
                normalized_ewb,
                active_sess["gstin"],
                active_sess["token"],
                endpoint_path="ewb/data",
                role="fallback",
            )
        if fallback_res.get("ok"):
            return {**fallback_res, "data_source": "cached_db", "fallback_used": True}

        fb_status = str(fallback_res.get("status") or primary_status)
        if fb_status in ("cancelled_ewb", "rate_limited", "access_denied", "auth_error", "invalid_number"):
            chosen_status = fb_status
            chosen_retry = fallback_res.get("retry_after_seconds")
            chosen_codes = list(fallback_res.get("error_codes") or [])
        elif primary_status == "nic_error" and fb_status == "not_found":
            chosen_status = "nic_error"
            chosen_retry = fallback_res.get("retry_after_seconds") or primary_res.get("retry_after_seconds")
            chosen_codes = list(primary_res.get("error_codes") or []) or list(fallback_res.get("error_codes") or [])
        else:
            chosen_status = fb_status
            chosen_retry = fallback_res.get("retry_after_seconds") or primary_res.get("retry_after_seconds")
            chosen_codes = list(fallback_res.get("error_codes") or []) or list(primary_res.get("error_codes") or [])

        return {
            "ok": False,
            "status": chosen_status,
            "error_codes": chosen_codes,
            "retry_after_seconds": chosen_retry,
            "fallback_used": True,
        }
    finally:
        if owns_client:
            await http_client.aclose()


def _is_in_transit_vehicle_entry(entry: dict[str, Any]) -> bool:
    """
    Returns True for NIC `In Transit` status entries (`transMode == '5'`, or `reasonRem` indicating
    In Transit when mode is empty) without an active road vehicle number.
    Never classifies a `transMode == '1'` (Road) entry as In Transit merely because `reasonCode == '4'`
    (which means 'First Time' per EasyWayBill API Annexure).
    """
    v_mode = str(entry.get("transMode") or "").strip()
    v_rr = str(entry.get("reasonRem") or "").strip().lower()
    if _clean_vehicle_no(entry.get("vehicleNo")):
        return False
    if v_mode == "5":
        return True
    if not v_mode and "in transit" in v_rr:
        return True
    return False


def _extract_current_vehicle_no(ewb_data: dict[str, Any]) -> str:
    """
    Extracts valid current active road vehicle number without picking historical/canceled moves.
    When top-level transMode is '5' (In Transit) or '1' (Road), inspects non-cancelled
    `vehicleDetails` chronologically from newest to oldest, skipping pure 'In Transit' extensions:
      - If a newer non-cancelled entry uses a non-road mode (2/3/4), returns ''.
      - If the latest non-cancelled road entry has a valid vehicle, returns it (even if top-level
        `vehicleNo` is empty for In Transit or holds an outdated vehicle number).
      - If the latest non-cancelled road entry replaced/cleared the vehicle without a valid number,
        returns '' without falling back to an older vehicle.
    """
    if ewb_data.get("optForMultivehicle"):
        return ""

    trans_mode = str(ewb_data.get("transMode") or "").strip()
    if trans_mode and trans_mode not in ("1", "5"):
        return ""

    top_raw_veh = _clean_text(ewb_data.get("vehicleNo"))
    top_veh = _clean_vehicle_no(ewb_data.get("vehicleNo"))
    details = ewb_data.get("vehicleDetails")
    if isinstance(details, list) and details:
        non_cancelled = [
            (idx, v)
            for idx, v in enumerate(details)
            if isinstance(v, dict) and not v.get("canceled")
        ]
        if not non_cancelled:
            return ""
        ordered_desc = sorted(
            non_cancelled,
            key=lambda pair: (
                _parse_api_datetime_sort_key(pair[1].get("enteredDate")),
                pair[0],
            ),
            reverse=True,
        )
        for _, v in ordered_desc:
            if _is_in_transit_vehicle_entry(v):
                continue
            v_mode = str(v.get("transMode") or "").strip()
            if v_mode and v_mode != "1":
                return ""
            return _clean_vehicle_no(v.get("vehicleNo"))

        # All non-cancelled entries in vehicleDetails were pure In-Transit status rows
        if trans_mode == "5":
            return ""
        if top_raw_veh and not top_veh:
            return ""
        return top_veh

    if trans_mode == "5":
        return ""
    if top_raw_veh and not top_veh:
        return ""
    return top_veh


SHARED_EWB_LR_KEYS: tuple[str, ...] = (
    "cngr *",
    "cngrgstno *",
    "cnge *",
    "cngegstno *",
    "orgrefcode",
    "destrefcode",
    "PickupPoint",
    "DeliveryPoint",
    "Vehicle No *",
)

_SHARED_OCR_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "ewaybilldt": ("ewaybilldt", "EwayBillDate", "eway_bill_date"),
    "cngr *": ("cngr *", "cngr", "consignor"),
    "cngrgstno *": ("cngrgstno *", "cngrgstno", "consignorgst"),
    "cnge *": ("cnge *", "cnge", "consignee"),
    "cngegstno *": ("cngegstno *", "cngegstno", "consigneegst"),
    "orgrefcode": ("orgrefcode", "Origen", "org", "from", "origin", "from station", "booking station"),
    "destrefcode": ("destrefcode", "Destination", "dest", "to", "destination", "deliveryat", "to station", "delivery station"),
    "PickupPoint": ("PickupPoint", "pickup_point", "pickuppoint"),
    "DeliveryPoint": ("DeliveryPoint", "delivery_point", "deliverypoint"),
    "Vehicle No *": ("Vehicle No *", "vehno", "Vehicle No", "vehicle_no", "truckno"),
}

_ROW_OCR_OVERRIDE_KEYS: tuple[str, ...] = (
    "invoice_no",
    "invoiceno",
    "invoice_date",
    "invoiedt",
    "valid_upto",
    "Valid Upto",
    "ewaybill_date",
    "invoice_value",
    "valgoods",
)


def _extract_shared_ocr_val(working: dict[str, Any], canonical_key: str) -> str:
    """Extracts the pre-enrichment OCR baseline for a shared LR field without inventing missing values."""
    for alias in _SHARED_OCR_FIELD_ALIASES.get(canonical_key, (canonical_key,)):
        raw = working.get(alias)
        if _is_empty_val(raw):
            continue
        if canonical_key == "ewaybilldt":
            parsed = _parse_api_date_ddmmyyyy(raw, validate_ewb_range=True)
            return parsed or _clean_text(raw)
        if canonical_key in ("cngrgstno *", "cngegstno *"):
            return _clean_gstin(raw) or _clean_text(raw)
        return _clean_text(raw)
    return ""

ROW_STATUS_MESSAGES: dict[str, str] = {
    "pending": "Pending",
    "loading": "Fetching details...",
    "success": "Details fetched successfully",
    "partial_success": "Details fetched successfully",
    "verified": "Details fetched successfully",
    "not_found": "E-Way Bill not found",
    "nic_error": "Could not retrieve E-Way Bill details from NIC",
    "cancelled_ewb": "This E-Way Bill is cancelled.",
    "missing_number": "E-Way Bill number required",
    "invalid_number": "Invalid E-Way Bill number",
    "server_error": "E-Way Bill server error",
    "network_error": "Unable to connect to server",
    "timeout": "Request timed out",
    "auth_error": "Authentication failed",
    "access_denied": "E-Way Bill access denied",
    "rate_limited": "API rate limit reached",
    "organization_required": "Organization selection required",
    "gstin_required": "GSTIN selection required",
    "offline": "Offline mode",
    "disabled": "Lookup disabled",
    "refresh_required": "Pending",
}


def _split_csv_list(raw: Any) -> list[str]:
    if _is_empty_val(raw):
        return []
    parts = [re.sub(r"\s+", " ", p.strip()) for p in re.split(r"[,;\r\n]+", str(raw))]
    return [p for p in parts if not _is_empty_val(p)]


def _parse_ewb_expiry_dt_ist(raw: Any) -> datetime | None:
    """Parses Easy Way Bill `validUpto` string into a timezone-aware IST datetime."""
    if _is_empty_val(raw):
        return None
    s = re.sub(r"\s+", " ", str(raw).strip())
    for fmt in (
        "%d/%m/%Y %I:%M:%S %p",
        "%d-%m-%Y %I:%M:%S %p",
        "%d/%m/%Y %I:%M %p",
        "%d-%m-%Y %I:%M %p",
        "%d/%m/%Y %H:%M:%S",
        "%d-%m-%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=IST_TZ)
        except ValueError:
            continue
    date_only = _parse_api_date_ddmmyyyy(raw, validate_ewb_range=True)
    if date_only:
        try:
            d, mo, y = (int(p) for p in date_only.split("-"))
            return datetime(y, mo, d, 23, 59, 59, tzinfo=IST_TZ)
        except ValueError:
            return None
    return None


def _evaluate_ewb_doc_status(
    ewb_data: dict[str, Any],
    *,
    now_ist: datetime | None = None,
) -> dict[str, Any]:
    """Classifies fetched E-Way Bill status into ACTIVE, EXPIRED, CANCEL, or UNKNOWN."""
    raw_status = _clean_text(ewb_data.get("status")).upper()
    is_cancelled = raw_status in ("CANCEL", "CANCELLED", "CANCELED", "CNL")
    valid_dt = _parse_ewb_expiry_dt_ist(ewb_data.get("validUpto"))
    current_ist = now_ist or datetime.now(IST_TZ)
    is_expired = (valid_dt is not None) and (valid_dt < current_ist)

    if is_cancelled:
        return {
            "ewb_doc_status": "CANCEL",
            "is_cancelled": True,
            "is_expired": is_expired,
            "validity_warning": "This E-Way Bill is cancelled.",
        }
    if is_expired:
        return {
            "ewb_doc_status": "EXPIRED",
            "is_cancelled": False,
            "is_expired": True,
            "validity_warning": "This E-Way Bill has expired.",
        }
    if raw_status in ("ACT", "ACTIVE") or (not raw_status and valid_dt is not None):
        return {
            "ewb_doc_status": "ACTIVE",
            "is_cancelled": False,
            "is_expired": False,
            "validity_warning": "",
        }
    return {
        "ewb_doc_status": raw_status or "UNKNOWN",
        "is_cancelled": False,
        "is_expired": False,
        "validity_warning": "",
    }


def _verify_field_values(
    field_type: str,
    ocr_val: Any,
    api_val: Any,
    *,
    reliable: bool = True,
) -> str:
    """
    Compares normalized OCR value vs API value for an associated record.
    Returns one of: `verified`, `mismatch_updated`, `auto_filled`,
    `ocr_preserved`, `verification_unavailable`, `missing`.
    """
    ocr_clean = "" if _is_empty_val(ocr_val) else str(ocr_val).strip()
    api_clean = "" if _is_empty_val(api_val) else str(api_val).strip()

    if not api_clean:
        return "ocr_preserved" if ocr_clean else "missing"
    if not reliable:
        return "verification_unavailable"
    if not ocr_clean:
        return "auto_filled"

    if field_type == "invoice_no":
        is_match = re.sub(r"\s+", "", ocr_clean).upper() == re.sub(r"\s+", "", api_clean).upper()
    elif field_type == "invoice_date":
        o_dt = _parse_api_date_ddmmyyyy(ocr_clean) or ocr_clean
        a_dt = _parse_api_date_ddmmyyyy(api_clean) or api_clean
        is_match = o_dt == a_dt
    elif field_type == "invoice_value":
        o_dec = _parse_decimal_positive(ocr_clean)
        a_dec = _parse_decimal_positive(api_clean)
        is_match = (
            o_dec is not None
            and a_dec is not None
            and o_dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            == a_dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        )
    else:
        is_match = _clean_text(ocr_clean).upper() == _clean_text(api_clean).upper()

    return "verified" if is_match else "mismatch_updated"


def _extract_aligned_ocr_rows(
    working: dict[str, Any],
    ewb_list: list[str],
    *,
    ocr_field_values: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """
    Captures pre-overwrite OCR baselines aligned per E-Way Bill without ever
    copying combined LR `valgoods` totals into individual multi-EWB rows.
    """
    n = len(ewb_list)
    inv_nos = _split_csv_list(working.get("invoiceno"))
    inv_dts = [_parse_api_date_ddmmyyyy(x) or x for x in _split_csv_list(working.get("invoiedt"))]
    inv_dts = [x for x in inv_dts if not _is_empty_val(x)]
    valid_dts = [
        _parse_api_date_ddmmyyyy(x, validate_ewb_range=True) or x
        for x in _split_csv_list(working.get("Valid Upto") or working.get("ValidUpto") or working.get("validupto"))
    ]
    valid_dts = [x for x in valid_dts if not _is_empty_val(x)]
    ewb_dts = [
        _parse_api_date_ddmmyyyy(x, validate_ewb_range=True) or x
        for x in _split_csv_list(working.get("ewaybilldt") or working.get("EwayBillDate"))
    ]
    ewb_dts = [x for x in ewb_dts if not _is_empty_val(x)]
    val_parts = _split_csv_valgoods(working.get("valgoods"))
    raw_val = _parse_positive_num_str(val_parts[0]) if len(val_parts) == 1 else (", ".join(val_parts) if val_parts else "")

    lr_ocr_summary: dict[str, str] = {}
    if working.get("invoiceno") and not _is_empty_val(working.get("invoiceno")):
        lr_ocr_summary["invoiceno"] = str(working["invoiceno"]).strip()
    if working.get("invoiedt") and not _is_empty_val(working.get("invoiedt")):
        lr_ocr_summary["invoiedt"] = str(working["invoiedt"]).strip()
    if raw_val:
        lr_ocr_summary["valgoods"] = raw_val
    if valid_dts:
        lr_ocr_summary["Valid Upto"] = ", ".join(valid_dts)
    if ewb_dts:
        lr_ocr_summary["ewaybilldt"] = ", ".join(ewb_dts)

    caller_ocr = ocr_field_values if isinstance(ocr_field_values, dict) else {}
    if "ewaybilldt" in caller_ocr:
        lr_ocr_summary["ewaybilldt"] = "" if caller_ocr["ewaybilldt"] is None else str(caller_ocr["ewaybilldt"]).strip()
    for sk in SHARED_EWB_LR_KEYS:
        if sk in caller_ocr:
            lr_ocr_summary[sk] = "" if caller_ocr[sk] is None else str(caller_ocr[sk]).strip()
        else:
            lr_ocr_summary[sk] = _extract_shared_ocr_val(working, sk)

    has_row_ocr_override = any(k in caller_ocr for k in _ROW_OCR_OVERRIDE_KEYS)
    rows: list[dict[str, Any]] = []
    if n == 1 and has_row_ocr_override:
        o_inv_no = _clean_text(ocr_field_values.get("invoice_no") or ocr_field_values.get("invoiceno"))
        o_inv_dt = _parse_api_date_ddmmyyyy(ocr_field_values.get("invoice_date") or ocr_field_values.get("invoiedt"))
        o_valid = _parse_api_date_ddmmyyyy(ocr_field_values.get("valid_upto") or ocr_field_values.get("Valid Upto"), validate_ewb_range=True)
        o_ewb_dt = _parse_api_date_ddmmyyyy(ocr_field_values.get("ewaybill_date") or ocr_field_values.get("ewaybilldt"), validate_ewb_range=True)
        o_val = _parse_positive_num_str(ocr_field_values.get("invoice_value") or ocr_field_values.get("valgoods"))
        rows.append({
            "invoice_no": o_inv_no,
            "invoice_date": o_inv_dt,
            "valid_upto": o_valid,
            "ewaybill_date": o_ewb_dt,
            "invoice_value": o_val,
            "invoice_no_reliable": bool(ocr_field_values.get("invoice_no_reliable", True)),
            "invoice_date_reliable": bool(ocr_field_values.get("invoice_date_reliable", True)),
            "invoice_value_reliable": bool(ocr_field_values.get("invoice_value_reliable", True)),
        })
        return rows, lr_ocr_summary

    for idx in range(n):
        if n == 1:
            o_inv_no = inv_nos[0] if len(inv_nos) == 1 else (str(working.get("invoiceno") or "").strip() if len(inv_nos) > 1 else "")
            inv_no_rel = len(inv_nos) <= 1
            o_inv_dt = inv_dts[0] if len(inv_dts) == 1 else ""
            inv_dt_rel = len(inv_dts) <= 1
            o_valid = valid_dts[0] if len(valid_dts) == 1 else ""
            o_ewb_dt = ewb_dts[0] if len(ewb_dts) == 1 else ""
            o_val = val_parts[0] if len(val_parts) == 1 else ""
            val_rel = True
        else:
            inv_no_rel = len(inv_nos) in (0, n)
            o_inv_no = inv_nos[idx] if len(inv_nos) == n else ""
            inv_dt_rel = len(inv_dts) in (0, n)
            o_inv_dt = inv_dts[idx] if len(inv_dts) == n else ""
            o_valid = valid_dts[idx] if len(valid_dts) == n else ""
            o_ewb_dt = ewb_dts[idx] if len(ewb_dts) == n else ""
            o_val = val_parts[idx] if len(val_parts) == n else ""
            # Only blank OCR or n-aligned CSV allows auto_filled/verified; scalar LR total leaves per-row comparison unavailable
            val_rel = len(val_parts) in (0, n)

        rows.append({
            "invoice_no": o_inv_no,
            "invoice_date": o_inv_dt,
            "valid_upto": o_valid,
            "ewaybill_date": o_ewb_dt,
            "invoice_value": o_val,
            "invoice_no_reliable": inv_no_rel,
            "invoice_date_reliable": inv_dt_rel,
            "invoice_value_reliable": val_rel,
        })
    return rows, lr_ocr_summary


def _split_csv_valgoods(raw: Any) -> list[str]:
    """Splits a single or comma-separated invoice value string while preserving thousands commas in a scalar number."""
    if _is_empty_val(raw):
        return []
    s = str(raw).strip()
    if "," not in s:
        v = _parse_positive_num_str(s)
        return [v] if v else []
    if ", " in s:
        raw_parts = [p.strip() for p in re.split(r",\s+", s) if p.strip()]
    elif re.fullmatch(r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?", s):
        v = _parse_positive_num_str(s)
        return [v] if v else []
    else:
        raw_parts = [p.strip() for p in s.split(",") if p.strip()]
    out: list[str] = []
    for p in raw_parts:
        v = _parse_positive_num_str(p)
        if v:
            out.append(v)
    return out


def _parse_decimal_positive(raw: Any) -> Decimal | None:
    if _is_empty_val(raw):
        return None
    cleaned = re.sub(r"[^0-9.]", "", str(raw).replace(",", ""))
    if not cleaned or cleaned.count(".") > 1:
        return None
    try:
        dec = Decimal(cleaned)
        return dec if dec > Decimal("0") else None
    except (InvalidOperation, ValueError):
        return None


def _parse_positive_num_str(raw: Any) -> str:
    dec = _parse_decimal_positive(raw)
    if dec is None:
        return ""
    rounded = dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if rounded == rounded.to_integral_value():
        return str(int(rounded))
    return format(rounded, "f").rstrip("0").rstrip(".")


def _format_total_valgoods_dec(dec: Decimal) -> str:
    rounded = dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{rounded:.2f}"


def _extract_ewb_record_fields(
    ewb_no: str,
    fetch_res: dict[str, Any],
    *,
    ocr_row: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Extracts normalized per-row metadata, verification status, and shared LR fields for one E-Way Bill."""
    ocr = dict(ocr_row or {})
    clean_ocr_vals = {
        k: str(ocr.get(k) or "").strip()
        for k in ("invoice_no", "invoice_date", "ewaybill_date", "valid_upto", "invoice_value")
        if str(ocr.get(k) or "").strip()
    }
    if not fetch_res.get("ok"):
        raw_err_status = str(fetch_res.get("status") or "server_error")
        ui_status = (
            "server_error"
            if raw_err_status == "nic_error"
            else ("access_denied" if raw_err_status == "cancelled_ewb" else raw_err_status)
        )
        msg = ROW_STATUS_MESSAGES.get(raw_err_status, STATUS_MESSAGES.get(raw_err_status, "E-Way Bill server error"))
        retry_after = fetch_res.get("retry_after_seconds")
        if raw_err_status == "rate_limited" and isinstance(retry_after, int) and retry_after > 0:
            msg = f"{msg} (retry after {retry_after}s)"
        return {
            "ewaybill_no": ewb_no,
            "invoice_no": str(ocr.get("invoice_no") or "").strip(),
            "invoice_date": str(ocr.get("invoice_date") or "").strip(),
            "ewaybill_date": str(ocr.get("ewaybill_date") or "").strip(),
            "valid_upto": str(ocr.get("valid_upto") or "").strip(),
            "invoice_value": str(ocr.get("invoice_value") or "").strip(),
            "status": ui_status,
            "api_error_status": raw_err_status,
            "message": msg,
            "updated_fields": [],
            "api_field_values": {},
            "ocr_field_values": clean_ocr_vals,
            "verification": {},
            "data_source": "",
            "fallback_used": bool(fetch_res.get("fallback_used", False)),
            "ewb_doc_status": "CANCEL" if raw_err_status == "cancelled_ewb" else "",
            "is_cancelled": raw_err_status == "cancelled_ewb",
            "is_expired": False,
            "validity_warning": "This E-Way Bill is cancelled." if raw_err_status == "cancelled_ewb" else "",
            "retry_after_seconds": retry_after,
            "doc_type": "",
        }, {}

    ewb_data = fetch_res["ewb_data"]
    ewb_date_fmt = _parse_api_date_ddmmyyyy(
        ewb_data.get("ewbDate") or ewb_data.get("ewayBillDate"),
        validate_ewb_range=True,
    )
    ewb_valid_fmt = _parse_api_date_ddmmyyyy(ewb_data.get("validUpto"), validate_ewb_range=True)
    doc_type = str(ewb_data.get("docType") or "").strip().upper()
    is_inv_doc = doc_type in ("INV", "BIL", "INVOICE", "")
    api_inv_no = _clean_text(ewb_data.get("docNo")) if is_inv_doc else ""
    api_inv_dt = _parse_api_date_ddmmyyyy(ewb_data.get("docDate"), validate_ewb_range=True) if is_inv_doc else ""
    api_inv_val = _parse_positive_num_str(ewb_data.get("totInvValue")) or _parse_positive_num_str(
        ewb_data.get("totalValue")
    )

    doc_status_info = _evaluate_ewb_doc_status(ewb_data)
    data_source = str(fetch_res.get("data_source") or "live_nic")
    fallback_used = bool(fetch_res.get("fallback_used", False))

    row_api_vals: dict[str, str] = {"ewaybill_no": ewb_no}
    row_updated: list[str] = ["ewaybill_no"]

    final_inv_no = api_inv_no or str(ocr.get("invoice_no") or "").strip()
    if api_inv_no:
        row_updated.append("invoice_no")
        row_api_vals["invoice_no"] = api_inv_no

    final_inv_dt = api_inv_dt or str(ocr.get("invoice_date") or "").strip()
    if api_inv_dt:
        row_updated.append("invoice_date")
        row_api_vals["invoice_date"] = api_inv_dt

    final_ewb_dt = ewb_date_fmt or str(ocr.get("ewaybill_date") or "").strip()
    if ewb_date_fmt:
        row_updated.append("ewaybill_date")
        row_api_vals["ewaybill_date"] = ewb_date_fmt

    final_valid_upto = ewb_valid_fmt or str(ocr.get("valid_upto") or "").strip()
    if ewb_valid_fmt:
        row_updated.append("valid_upto")
        row_api_vals["valid_upto"] = ewb_valid_fmt

    final_inv_val = api_inv_val or str(ocr.get("invoice_value") or "").strip()
    if api_inv_val:
        row_updated.append("invoice_value")
        row_api_vals["invoice_value"] = api_inv_val

    verification = {
        "invoice_no": _verify_field_values(
            "invoice_no", ocr.get("invoice_no"), api_inv_no, reliable=bool(ocr.get("invoice_no_reliable", True))
        ),
        "invoice_date": _verify_field_values(
            "invoice_date", ocr.get("invoice_date"), api_inv_dt, reliable=bool(ocr.get("invoice_date_reliable", True))
        ),
        "invoice_value": _verify_field_values(
            "invoice_value", ocr.get("invoice_value"), api_inv_val, reliable=bool(ocr.get("invoice_value_reliable", True))
        ),
    }
    print(
        f"[EasyWayBill] Verification ewbNo={ewb_no} source={data_source} "
        f"inv={verification['invoice_no']} dt={verification['invoice_date']} "
        f"val={verification['invoice_value']} doc_status={doc_status_info['ewb_doc_status']}"
    )

    consignee_name = _clean_text(ewb_data.get("toTrdName")) or _clean_text(ewb_data.get("shipToTradeName"))
    from_place = _clean_location_place(ewb_data.get("fromPlace"))
    to_place = _clean_location_place(ewb_data.get("toPlace"))
    shared_candidates = {
        "ewaybilldt": ewb_date_fmt,
        "cngr *": _clean_text(ewb_data.get("fromTrdName")),
        "cngrgstno *": _clean_gstin(ewb_data.get("fromGstin")),
        "cnge *": consignee_name,
        "cngegstno *": _clean_gstin(ewb_data.get("toGstin")),
        "orgrefcode": from_place,
        "destrefcode": to_place,
        "PickupPoint": from_place,
        "DeliveryPoint": to_place,
        "Vehicle No *": _extract_current_vehicle_no(ewb_data),
    }
    for sk, sv in shared_candidates.items():
        if sv:
            row_api_vals[sk] = sv

    validity_warning = doc_status_info["validity_warning"]
    row_item = {
        "ewaybill_no": ewb_no,
        "invoice_no": final_inv_no,
        "invoice_date": final_inv_dt,
        "ewaybill_date": final_ewb_dt,
        "valid_upto": final_valid_upto,
        "invoice_value": final_inv_val,
        "status": "success",
        "message": validity_warning or ROW_STATUS_MESSAGES["success"],
        "updated_fields": row_updated,
        "api_field_values": row_api_vals,
        "ocr_field_values": clean_ocr_vals,
        "verification": verification,
        "data_source": data_source,
        "fallback_used": fallback_used,
        "ewb_doc_status": doc_status_info["ewb_doc_status"],
        "is_cancelled": doc_status_info["is_cancelled"],
        "is_expired": doc_status_info["is_expired"],
        "validity_warning": validity_warning,
        "doc_type": doc_type,
    }
    return row_item, shared_candidates


def _build_stub_ewb_items(
    ewb_list: list[str],
    status: str,
    *,
    ocr_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    msg = ROW_STATUS_MESSAGES.get(status, STATUS_MESSAGES.get(status, ""))
    items: list[dict[str, Any]] = []
    for idx, ewb in enumerate(ewb_list):
        ocr = ocr_rows[idx] if (ocr_rows and idx < len(ocr_rows)) else {}
        clean_ocr_vals = {
            k: str(ocr.get(k) or "").strip()
            for k in ("invoice_no", "invoice_date", "ewaybill_date", "valid_upto", "invoice_value")
            if str(ocr.get(k) or "").strip()
        }
        items.append({
            "ewaybill_no": ewb,
            "invoice_no": str(ocr.get("invoice_no") or "").strip(),
            "invoice_date": str(ocr.get("invoice_date") or "").strip(),
            "ewaybill_date": str(ocr.get("ewaybill_date") or "").strip(),
            "valid_upto": str(ocr.get("valid_upto") or "").strip(),
            "invoice_value": str(ocr.get("invoice_value") or "").strip(),
            "status": status,
            "message": msg,
            "updated_fields": [],
            "api_field_values": {},
            "ocr_field_values": clean_ocr_vals,
            "verification": {},
            "data_source": "",
            "fallback_used": False,
            "ewb_doc_status": "CANCEL" if status == "cancelled_ewb" else "",
            "is_cancelled": status == "cancelled_ewb",
            "is_expired": False,
            "validity_warning": "This E-Way Bill is cancelled." if status == "cancelled_ewb" else "",
            "doc_type": "",
        })
    return items


def _sync_alias_if_present(
    data: dict[str, Any],
    value: str,
    primary_keys: tuple[str, ...],
    optional_keys: tuple[str, ...] = (),
) -> None:
    """Writes canonical keys and updates any already-present legacy aliases without injecting shadow keys."""
    for pk in primary_keys:
        data[pk] = value
    for ok in optional_keys:
        if ok in data:
            data[ok] = value


def _apply_field_aliases(data: dict[str, Any], canonical_key: str, new_val: str) -> None:
    if canonical_key == "cngr *":
        data["cngr *"] = new_val
        data["cngr"] = new_val
    elif canonical_key == "cngrgstno *":
        data["cngrgstno *"] = new_val
        data["cngrgstno"] = new_val
    elif canonical_key == "cnge *":
        data["cnge *"] = new_val
        data["cnge"] = new_val
    elif canonical_key == "cngegstno *":
        data["cngegstno *"] = new_val
        data["cngegstno"] = new_val
    elif canonical_key == "ewaybillno":
        data["ewaybillno"] = new_val
    elif canonical_key == "ewaybilldt":
        data["ewaybilldt"] = new_val
        data["EwayBillDate"] = new_val
    elif canonical_key == "Valid Upto":
        data["Valid Upto"] = new_val
        data["ValidUpto"] = new_val
        data["validupto"] = new_val
    elif canonical_key == "invoiceno":
        data["invoiceno"] = new_val
    elif canonical_key == "invoiedt":
        data["invoiedt"] = new_val
    elif canonical_key == "orgrefcode":
        _sync_alias_if_present(data, new_val, ("orgrefcode", "Origen"), ("org", "from", "origin"))
    elif canonical_key == "destrefcode":
        _sync_alias_if_present(
            data, new_val, ("destrefcode", "Destination"), ("dest", "to", "destination", "deliveryat")
        )
    elif canonical_key == "PickupPoint":
        _sync_alias_if_present(data, new_val, ("PickupPoint",), ("pickup_point", "pickuppoint"))
    elif canonical_key == "DeliveryPoint":
        _sync_alias_if_present(data, new_val, ("DeliveryPoint",), ("delivery_point", "deliverypoint"))
    elif canonical_key == "Vehicle No *":
        _sync_alias_if_present(data, new_val, ("Vehicle No *", "vehno"), ("Vehicle No", "vehicle_no", "truckno"))
    elif canonical_key == "valgoods":
        data["valgoods"] = new_val


_ROW_TO_CANONICAL_FIELD: dict[str, str] = {
    "ewaybill_no": "ewaybillno",
    "invoice_no": "invoiceno",
    "invoice_date": "invoiedt",
    "valid_upto": "Valid Upto",
    "invoice_value": "valgoods",
}


async def enrich_ocr_result(
    data_dict: dict[str, Any],
    *,
    manual_fields: set[str] | None = None,
    config: EasyWayBillConfig | None = None,
    session_manager: EasyWayBillSessionManager | None = None,
    client: httpx.AsyncClient | None = None,
    requested_ewaybill_no: str | None = None,
    semaphore: asyncio.Semaphore | RoundRobinSemaphore | None = None,
    ocr_field_values: dict[str, Any] | None = None,
    round_robin_key: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Fetches Easy Way Bill details for 1 or multiple valid 12-digit E-Way Bill numbers
    (with bounded concurrent requests) and populates LR & per-record fields directly.

    Preserves OCR values when the API fails or returns empty fields, never writes incomplete
    partial API totals over existing OCR `valgoods`, and never modifies `grdt *`,
    `Valid Up to *`, or `Customer Name *`.
    """
    working = dict(data_dict or {})
    raw_manual = set(manual_fields or ())
    manual_set = set(raw_manual)
    for mf in raw_manual:
        mapped = _ROW_TO_CANONICAL_FIELD.get(mf)
        if mapped:
            manual_set.add(mapped)
    cfg = config or load_ewaybill_config()

    raw_ewb = (
        requested_ewaybill_no
        if requested_ewaybill_no is not None
        else (working.get("ewaybillno") or working.get("EwayBillNo") or "")
    )
    if _is_empty_val(raw_ewb):
        if not cfg.enabled:
            print("[EasyWayBill] Skipped lookup (EWAYBILL_ENABLED=false, ewb=none)")
            return working, build_enrichment_meta("disabled")
        print("[EasyWayBill] Skipped lookup (no E-Way Bill number extracted from LR)")
        return working, build_enrichment_meta("missing_number")

    ewb_list = extract_ewaybill_numbers(raw_ewb)
    if not ewb_list:
        if not cfg.enabled:
            return working, build_enrichment_meta("disabled")
        print(f"[EasyWayBill] Skipped lookup (invalid E-Way Bill number: {str(raw_ewb)!r})")
        return working, build_enrichment_meta("invalid_number")

    ewb_summary = ", ".join(ewb_list)
    ocr_rows, lr_ocr_summary = _extract_aligned_ocr_rows(
        working,
        ewb_list,
        ocr_field_values=ocr_field_values,
    )
    if not cfg.enabled:
        print(f"[EasyWayBill] Skipped lookup (EWAYBILL_ENABLED=false, ewb={ewb_summary})")
        return working, build_enrichment_meta(
            "disabled",
            ewaybill_no=ewb_summary,
            ocr_field_values=lr_ocr_summary,
            ewaybill_items=_build_stub_ewb_items(ewb_list, "disabled", ocr_rows=ocr_rows),
        )
    if not has_configured_credentials(cfg):
        print(f"[EasyWayBill] Skipped API call (EWAYBILL_USERID or EWAYBILL_PASSWORD missing/placeholder in .env, ewb={ewb_summary})")
        return working, build_enrichment_meta(
            "auth_error",
            ewaybill_no=ewb_summary,
            ocr_field_values=lr_ocr_summary,
            ewaybill_items=_build_stub_ewb_items(ewb_list, "auth_error", ocr_rows=ocr_rows),
        )

    print(f"[EasyWayBill] Starting lookup for {len(ewb_list)} E-Way Bill(s): {ewb_summary}")

    context = {
        "cngrgstno *": working.get("cngrgstno *") or working.get("cngrgstno") or "",
        "cngegstno *": working.get("cngegstno *") or working.get("cngegstno") or "",
        "Customer Name *": working.get("Customer Name *") or working.get("Customer") or "",
        "cngr *": working.get("cngr *") or working.get("cngr") or "",
    }

    mgr = session_manager or _DEFAULT_SESSION_MANAGER
    sem = semaphore or get_ewb_request_semaphore(cfg.max_concurrent_requests)
    rr_key = str(round_robin_key or "").strip() or f"lr_{uuid.uuid4().hex[:8]}"
    owns_client = client is None
    http_client = client or httpx.AsyncClient()

    try:
        sess_res = await mgr.get_valid_session(cfg, client=http_client, context=context)
        if not sess_res.get("ok"):
            err_status = str(sess_res.get("status") or "auth_error")
            return working, build_enrichment_meta(
                err_status,
                ewaybill_no=ewb_summary,
                ocr_field_values=lr_ocr_summary,
                ewaybill_items=_build_stub_ewb_items(ewb_list, err_status, ocr_rows=ocr_rows),
            )

        async def _fetch_one(single_ewb: str) -> dict[str, Any]:
            try:
                return await fetch_ewaybill_details(
                    single_ewb,
                    config=cfg,
                    session_manager=mgr,
                    client=http_client,
                    context=context,
                    semaphore=sem,
                    round_robin_key=rr_key,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc_one:
                print(f"[EasyWayBill] Lookup error for {single_ewb}: {type(exc_one).__name__}")
                return {"ok": False, "status": "server_error"}

        if len(ewb_list) == 1:
            fetch_results = [await _fetch_one(ewb_list[0])]
        else:
            batches = (len(ewb_list) + max(1, cfg.max_concurrent_requests) - 1) // max(1, cfg.max_concurrent_requests)
            deadline = max(cfg.timeout_seconds * batches * 2 + 5.0, 25.0)
            tasks = [asyncio.create_task(_fetch_one(ewb)) for ewb in ewb_list]
            try:
                raw_results = await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=deadline,
                )
            except asyncio.TimeoutError:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raw_results = [t.result() if (t.done() and not t.cancelled() and not t.exception()) else {"ok": False, "status": "timeout"} for t in tasks]

            fetch_results = []
            for r in raw_results:
                if isinstance(r, dict):
                    fetch_results.append(r)
                else:
                    fetch_results.append({"ok": False, "status": "server_error"})
    finally:
        if owns_client:
            await http_client.aclose()

    row_items: list[dict[str, Any]] = []
    shared_candidates_list: list[dict[str, str]] = []
    for idx, (ewb_no, f_res) in enumerate(zip(ewb_list, fetch_results)):
        r_item, r_shared = _extract_ewb_record_fields(ewb_no, f_res, ocr_row=ocr_rows[idx])
        if len(ewb_list) == 1 and manual_set:
            filtered_row_updated = []
            for rf in r_item.get("updated_fields", []):
                canon = _ROW_TO_CANONICAL_FIELD.get(rf, rf)
                if rf not in manual_set and canon not in manual_set:
                    filtered_row_updated.append(rf)
            r_item["updated_fields"] = filtered_row_updated
            for rf, canon in _ROW_TO_CANONICAL_FIELD.items():
                if canon in manual_set and not _is_empty_val(working.get(canon)):
                    r_item[rf] = str(working[canon]).strip()
        row_items.append(r_item)
        if r_item["status"] == "success":
            shared_candidates_list.append(r_shared)

    has_cancelled = any(bool(it.get("is_cancelled")) for it in row_items)
    has_expired = any(bool(it.get("is_expired")) for it in row_items)
    validity_warning = (
        "This E-Way Bill is cancelled."
        if has_cancelled
        else ("This E-Way Bill has expired." if has_expired else "")
    )
    data_sources: list[str] = []
    for it in row_items:
        ds = str(it.get("data_source") or "").strip()
        if ds and ds not in data_sources:
            data_sources.append(ds)
    fallback_used = any(bool(it.get("fallback_used")) for it in row_items)

    succeeded_count = len(shared_candidates_list)
    if succeeded_count == 0:
        first_err = row_items[0]["status"] if row_items else "server_error"
        fail_msg = row_items[0].get("message") if row_items else None
        return working, build_enrichment_meta(
            first_err,
            ewaybill_no=ewb_summary,
            ocr_field_values=lr_ocr_summary,
            data_sources=data_sources,
            fallback_used=fallback_used,
            validity_warning=validity_warning,
            has_expired=has_expired,
            has_cancelled=has_cancelled,
            ewaybill_items=row_items,
            message=fail_msg if len(row_items) == 1 else (validity_warning or None),
        )

    if "ewaybillno" not in manual_set:
        _apply_field_aliases(working, "ewaybillno", ewb_summary)

    candidate_fields: dict[str, str] = {}
    api_backed_lr_fields: set[str] = set()

    if len(ewb_list) == 1:
        single_item = row_items[0]
        single_shared = shared_candidates_list[0]
        single_uf = set(single_item.get("updated_fields") or [])
        for sk in SHARED_EWB_LR_KEYS:
            if single_shared.get(sk):
                candidate_fields[sk] = single_shared[sk]
                api_backed_lr_fields.add(sk)
        if single_item["ewaybill_date"] and "ewaybill_date" in single_uf:
            candidate_fields["ewaybilldt"] = single_item["ewaybill_date"]
            api_backed_lr_fields.add("ewaybilldt")
        if single_item["valid_upto"] and "valid_upto" in single_uf:
            candidate_fields["Valid Upto"] = single_item["valid_upto"]
            api_backed_lr_fields.add("Valid Upto")
        if single_item["invoice_no"] and "invoice_no" in single_uf:
            candidate_fields["invoiceno"] = single_item["invoice_no"]
            api_backed_lr_fields.add("invoiceno")
        if single_item["invoice_date"] and "invoice_date" in single_uf:
            candidate_fields["invoiedt"] = single_item["invoice_date"]
            api_backed_lr_fields.add("invoiedt")
        if single_item["invoice_value"] and "invoice_value" in single_uf:
            candidate_fields["valgoods"] = single_item["invoice_value"]
            api_backed_lr_fields.add("valgoods")
    else:
        for sk in SHARED_EWB_LR_KEYS:
            vals = [sc[sk] for sc in shared_candidates_list if sc.get(sk)]
            if not vals:
                continue
            norms = {re.sub(r"\s+", " ", v).strip().upper() for v in vals}
            if len(norms) == 1:
                candidate_fields[sk] = vals[0]
                api_backed_lr_fields.add(sk)
            elif sk not in manual_set and isinstance(ocr_field_values, dict) and sk in ocr_field_values:
                _apply_field_aliases(working, sk, lr_ocr_summary.get(sk, ""))

        ewb_dt_vals = [it["ewaybill_date"] for it in row_items if it.get("ewaybill_date")]
        if ewb_dt_vals:
            candidate_fields["ewaybilldt"] = ", ".join(ewb_dt_vals)
            if any("ewaybill_date" in (it.get("updated_fields") or []) for it in row_items):
                api_backed_lr_fields.add("ewaybilldt")

        inv_nos = [it["invoice_no"] for it in row_items if it["invoice_no"]]
        if inv_nos:
            candidate_fields["invoiceno"] = ", ".join(inv_nos)
            if any("invoice_no" in (it.get("updated_fields") or []) for it in row_items):
                api_backed_lr_fields.add("invoiceno")

        inv_dts = [it["invoice_date"] for it in row_items if it["invoice_date"]]
        if inv_dts:
            candidate_fields["invoiedt"] = ", ".join(inv_dts)
            if any("invoice_date" in (it.get("updated_fields") or []) for it in row_items):
                api_backed_lr_fields.add("invoiedt")

        valid_dts = [it["valid_upto"] for it in row_items if it["valid_upto"]]
        if valid_dts:
            candidate_fields["Valid Upto"] = ", ".join(valid_dts)
            if any("valid_upto" in (it.get("updated_fields") or []) for it in row_items):
                api_backed_lr_fields.add("Valid Upto")

        inv_vals: list[str] = []
        rows_with_val = 0
        for it in row_items:
            val_str = _parse_positive_num_str(it.get("invoice_value"))
            if not val_str:
                continue
            rows_with_val += 1
            inv_vals.append(val_str)

        all_complete_values = (succeeded_count == len(row_items) and rows_with_val == len(row_items))
        if inv_vals and (all_complete_values or _is_empty_val(working.get("valgoods"))):
            candidate_fields["valgoods"] = ", ".join(inv_vals)
            if any("invoice_value" in (it.get("updated_fields") or []) for it in row_items):
                api_backed_lr_fields.add("valgoods")

    updated_fields: list[str] = []
    api_field_values: dict[str, str] = {}
    has_manual_skips = False

    if len(ewb_list) > 1 and "ewaybillno" not in manual_set:
        updated_fields.append("ewaybillno")
        api_field_values["ewaybillno"] = ewb_summary

    for field_key, api_val in candidate_fields.items():
        if not api_val:
            continue
        if field_key in manual_set:
            has_manual_skips = True
            continue
        _apply_field_aliases(working, field_key, api_val)
        if field_key in api_backed_lr_fields:
            if field_key not in updated_fields:
                updated_fields.append(field_key)
            api_field_values[field_key] = api_val

    agg_verification: dict[str, Any] = {
        "rows": [dict(it.get("verification") or {}) for it in row_items],
    }
    if candidate_fields.get("valgoods") and "valgoods" in api_backed_lr_fields and len(row_items) == 1:
        agg_verification["combined_invoice_value"] = _verify_field_values(
            "invoice_value",
            lr_ocr_summary.get("valgoods"),
            candidate_fields.get("valgoods"),
            reliable=True,
        )

    if not updated_fields:
        final_status = "verified"
    elif (
        succeeded_count < len(row_items)
        or has_manual_skips
        or not (candidate_fields.get("ewaybilldt") and candidate_fields.get("cngr *") and candidate_fields.get("cnge *"))
    ):
        final_status = "partial_success"
    else:
        final_status = "success"

    final_msg: str | None = None
    if len(ewb_list) == 1 and validity_warning:
        final_msg = validity_warning
    elif validity_warning:
        final_msg = f"{STATUS_MESSAGES[final_status]} ({validity_warning})"

    print(
        f"[EasyWayBill] Enrichment complete: ewbCount={len(row_items)}, succeeded={succeeded_count}, "
        f"sources={data_sources}, status={final_status}, updated_fields={updated_fields}"
        + (f", warning={validity_warning!r}" if validity_warning else "")
    )
    return working, build_enrichment_meta(
        final_status,
        ewaybill_no=ewb_summary,
        updated_fields=updated_fields,
        api_field_values=api_field_values,
        ocr_field_values=lr_ocr_summary,
        verification=agg_verification,
        data_sources=data_sources,
        fallback_used=fallback_used,
        validity_warning=validity_warning,
        has_expired=has_expired,
        has_cancelled=has_cancelled,
        ewaybill_items=row_items,
        message=final_msg,
    )
