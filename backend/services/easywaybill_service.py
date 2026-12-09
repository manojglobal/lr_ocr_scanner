"""
Dynamic Easy Way Bill API client, JWT session manager, and OCR enrichment helpers.

Read-only integration for Box N Freight (BNF) OCR to Excel backend.
Never logs or exposes credentials, bearer tokens, or raw API payloads.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import threading
import uuid
import weakref
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
}

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z0-9]{13}$")
VEHICLE_NO_REGEX = re.compile(
    r"^(?:[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{3,4}|[A-Z]{3}\d{4}|(?:DF|TM|BP|NP)[A-Z0-9]{5,15})$"
)
TOKEN_EXPIRED_CODES = {"105", "106", "238"}
ACCESS_DENIED_CODES = {"111", "278", "358", "359", "360", "369", "370", "656"}
RATE_LIMIT_CODES = {"658"}
INVALID_EWB_CODES = {"301", "344", "395"}
CONFIRMED_NOT_FOUND_CODES = {"418", "604"}
CREDENTIAL_FAILURE_CODES = {"101", "102", "107", "108"}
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


def _clean_vehicle_no(val: Any) -> str:
    if _is_empty_val(val):
        return ""
    cleaned = re.sub(r"[^A-Z0-9]", "", str(val).upper())
    if len(cleaned) < 6 or len(cleaned) > 16:
        return ""
    return cleaned if VEHICLE_NO_REGEX.match(cleaned) else ""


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

    if (code_set & INVALID_EWB_CODES) or any(
        phrase in msg_low
        for phrase in ("invalid eway bill number", "invalid e-way bill number", "eway bill number should be numeric")
    ):
        return "invalid_number", False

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
    print(f"[EasyWayBill] Calling API 1: POST {url}")
    try:
        resp = await client.post(
            url,
            headers={"Content-Type": "application/json"},
            json={"userid": config.userid, "password": config.password},
            timeout=config.timeout_seconds,
        )
    except httpx.TimeoutException:
        print("[EasyWayBill] API 1 timeout on /auth/initlogin")
        return {"ok": False, "status": "timeout"}
    except httpx.RequestError as exc:
        print(f"[EasyWayBill] API 1 network error on /auth/initlogin: {type(exc).__name__}")
        return {"ok": False, "status": "network_error"}

    try:
        payload = resp.json()
    except Exception:
        status, _ = _classify_api_failure(resp.status_code, None, resp.text, is_login=True)
        print(f"[EasyWayBill] API 1 invalid JSON (http={resp.status_code}) -> {status}")
        return {"ok": False, "status": status}

    if not isinstance(payload, dict):
        return {"ok": False, "status": "server_error"}

    if resp.status_code >= 400 or payload.get("status") != 1:
        status, _ = _classify_api_failure(resp.status_code, payload, resp.text, is_login=True)
        codes, msg = _extract_error_codes_and_message(payload)
        print(f"[EasyWayBill] API 1 failed (http={resp.status_code}, api_status={payload.get('status')}, codes={codes}, msg={msg!r}) -> {status}")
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

    print(f"[EasyWayBill] API 1 OK (http={resp.status_code}, orgs_count={len(orgs)})")
    return {"ok": True, "token": token, "orgs": orgs}


async def complete_login(
    client: httpx.AsyncClient,
    config: EasyWayBillConfig,
    initial_token: str,
    org_id: str,
) -> dict[str, Any]:
    """API 2: POST /auth/completelogin -> exchanges initial token + lowercase orgid for final JWT."""
    url = f"{config.base_url}/auth/completelogin"
    print(f"[EasyWayBill] Calling API 2: POST {url} (orgid={org_id})")
    try:
        resp = await client.post(
            url,
            headers={"Content-Type": "application/json"},
            json={"token": initial_token, "orgid": str(org_id)},
            timeout=config.timeout_seconds,
        )
    except httpx.TimeoutException:
        print("[EasyWayBill] API 2 timeout on /auth/completelogin")
        return {"ok": False, "status": "timeout"}
    except httpx.RequestError as exc:
        print(f"[EasyWayBill] API 2 network error on /auth/completelogin: {type(exc).__name__}")
        return {"ok": False, "status": "network_error"}

    try:
        payload = resp.json()
    except Exception:
        status, _ = _classify_api_failure(resp.status_code, None, resp.text, is_login=True)
        print(f"[EasyWayBill] API 2 invalid JSON (http={resp.status_code}) -> {status}")
        return {"ok": False, "status": status}

    if not isinstance(payload, dict):
        return {"ok": False, "status": "server_error"}

    if resp.status_code >= 400 or payload.get("status") != 1:
        status, _ = _classify_api_failure(resp.status_code, payload, resp.text, is_login=True)
        codes, msg = _extract_error_codes_and_message(payload)
        print(f"[EasyWayBill] API 2 failed (http={resp.status_code}, api_status={payload.get('status')}, codes={codes}, msg={msg!r}) -> {status}")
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
    print(f"[EasyWayBill] API 2 OK (http={resp.status_code}, exp_utc={exp_str})")
    return {"ok": True, "token": final_token, "expires_at": expires_at}


async def get_registered_businesses(
    client: httpx.AsyncClient,
    config: EasyWayBillConfig,
    final_token: str,
) -> dict[str, Any]:
    """API 3: GET /org/getbusiness -> fetches registered GSTIN/Transporter records."""
    url = f"{config.base_url}/org/getbusiness"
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
        print("[EasyWayBill] API 3 timeout on /org/getbusiness")
        return {"ok": False, "status": "timeout"}
    except httpx.RequestError as exc:
        print(f"[EasyWayBill] API 3 network error on /org/getbusiness: {type(exc).__name__}")
        return {"ok": False, "status": "network_error"}

    try:
        payload = resp.json()
    except Exception:
        status, _ = _classify_api_failure(resp.status_code, None, resp.text, is_login=False)
        print(f"[EasyWayBill] API 3 invalid JSON (http={resp.status_code}) -> {status}")
        return {"ok": False, "status": status}

    if not isinstance(payload, dict):
        return {"ok": False, "status": "server_error"}

    if resp.status_code >= 400 or payload.get("status") != 1:
        status, _ = _classify_api_failure(resp.status_code, payload, resp.text, is_login=False)
        codes, msg = _extract_error_codes_and_message(payload)
        print(f"[EasyWayBill] API 3 failed (http={resp.status_code}, api_status={payload.get('status')}, codes={codes}, msg={msg!r}) -> {status}")
        return {"ok": False, "status": status}

    businesses = payload.get("response")
    if not isinstance(businesses, list):
        return {"ok": False, "status": "gstin_required"}
    print(f"[EasyWayBill] API 3 OK (http={resp.status_code}, businesses_count={len(businesses)})")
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


def get_default_session_manager() -> EasyWayBillSessionManager:
    return _DEFAULT_SESSION_MANAGER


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
                "enteredDate": v.get("enteredDate"),
                "canceled": bool(v.get("canceled", False)),
            })

    return {
        "ewbNo": str(raw_resp.get("ewbNo") or "").strip(),
        "ewbDate": raw_resp.get("ewbDate"),
        "validUpto": raw_resp.get("validUpto"),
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


async def _call_ewb_data_once(
    client: httpx.AsyncClient,
    config: EasyWayBillConfig,
    ewb_no: str,
    gstin: str,
    token: str,
) -> dict[str, Any]:
    url = f"{config.base_url}/ewb/data"
    print(f"[EasyWayBill] Calling API 4: GET {url}?ewbNo={ewb_no}&gstin={gstin}")
    try:
        resp = await client.get(
            url,
            params={"ewbNo": ewb_no, "gstin": gstin},
            headers={"Authorization": f"Bearer {token}"},
            timeout=config.timeout_seconds,
        )
    except httpx.TimeoutException:
        print(f"[EasyWayBill] API 4 timeout for ewbNo={ewb_no}")
        return {"ok": False, "status": "timeout", "token_expired": False}
    except httpx.RequestError as exc:
        print(f"[EasyWayBill] API 4 network error for ewbNo={ewb_no}: {type(exc).__name__}")
        return {"ok": False, "status": "network_error", "token_expired": False}

    try:
        payload = resp.json()
    except Exception:
        status, tok_exp = _classify_api_failure(resp.status_code, None, resp.text, is_login=False)
        print(f"[EasyWayBill] API 4 invalid JSON (http={resp.status_code}) -> {status}")
        return {"ok": False, "status": status, "token_expired": tok_exp}

    if not isinstance(payload, dict):
        return {"ok": False, "status": "server_error", "token_expired": False}

    if resp.status_code >= 400 or payload.get("status") != 1:
        status, tok_exp = _classify_api_failure(resp.status_code, payload, resp.text, is_login=False)
        codes, msg = _extract_error_codes_and_message(payload)
        print(f"[EasyWayBill] API 4 failed (http={resp.status_code}, api_status={payload.get('status')}, codes={codes}, msg={msg!r}) -> {status}")
        return {"ok": False, "status": status, "token_expired": tok_exp}

    inner = payload.get("response")
    if not isinstance(inner, dict):
        return {"ok": False, "status": "server_error", "token_expired": False}

    sanitized = _sanitize_ewb_response_payload(inner)
    returned_ewb = re.sub(r"\D", "", sanitized.get("ewbNo") or "")
    if returned_ewb != ewb_no:
        print(f"[EasyWayBill] API 4 ewbNo mismatch: requested={ewb_no}, returned={returned_ewb}")
        return {"ok": False, "status": "server_error", "token_expired": False}

    print(f"[EasyWayBill] API 4 OK (http={resp.status_code}, ewbNo={ewb_no})")
    return {"ok": True, "ewb_data": sanitized}


async def fetch_ewaybill_details(
    ewb_no: str,
    *,
    config: EasyWayBillConfig | None = None,
    session_manager: EasyWayBillSessionManager | None = None,
    client: httpx.AsyncClient | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    API 4: Fetches E-Way Bill details using a cached/renewed session.
    Performs at most ONE authentication retry if API 4 rejects an expired token.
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
    owns_client = client is None
    http_client = client or httpx.AsyncClient()
    try:
        sess_res = await mgr.get_valid_session(cfg, client=http_client, context=context)
        if not sess_res.get("ok"):
            return {"ok": False, "status": sess_res.get("status", "auth_error")}

        sess = sess_res["session"]
        first_res = await _call_ewb_data_once(
            http_client, cfg, normalized_ewb, sess["gstin"], sess["token"]
        )
        if first_res.get("ok"):
            return first_res

        if not first_res.get("token_expired"):
            return {"ok": False, "status": first_res.get("status", "server_error")}

        refresh_res = await mgr.get_valid_session(
            cfg,
            client=http_client,
            context=context,
            force_refresh=True,
            rejected_token=sess["token"],
        )
        if not refresh_res.get("ok"):
            return {"ok": False, "status": refresh_res.get("status", "auth_error")}

        refreshed_sess = refresh_res["session"]
        second_res = await _call_ewb_data_once(
            http_client, cfg, normalized_ewb, refreshed_sess["gstin"], refreshed_sess["token"]
        )
        if second_res.get("ok"):
            return second_res

        return {"ok": False, "status": second_res.get("status", "auth_error")}
    finally:
        if owns_client:
            await http_client.aclose()


def _extract_current_vehicle_no(ewb_data: dict[str, Any]) -> str:
    """
    Extracts valid current active road vehicle number without picking historical/canceled moves.
    """
    if ewb_data.get("optForMultivehicle"):
        return ""

    trans_mode = str(ewb_data.get("transMode") or "").strip()
    if trans_mode and trans_mode != "1":
        return ""

    top_veh = _clean_vehicle_no(ewb_data.get("vehicleNo"))
    details = ewb_data.get("vehicleDetails")
    if isinstance(details, list) and details:
        active_road = [
            v for v in details
            if not v.get("canceled") and str(v.get("transMode") or "1").strip() in ("", "1")
        ]
        if active_road:
            latest = max(active_road, key=lambda v: _parse_api_datetime_sort_key(v.get("enteredDate")))
            latest_veh = _clean_vehicle_no(latest.get("vehicleNo"))
            if top_veh and latest_veh and top_veh != latest_veh:
                return top_veh
            return latest_veh or top_veh

    return top_veh


def _parse_positive_num_str(raw: Any) -> str:
    if _is_empty_val(raw):
        return ""
    s = re.sub(r"[^0-9.]", "", str(raw).replace(",", ""))
    if not s:
        return ""
    try:
        val = float(s)
        if val <= 0:
            return ""
        return f"{int(val)}" if val.is_integer() else f"{val:.2f}".rstrip("0").rstrip(".")
    except ValueError:
        return ""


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
    elif canonical_key == "Vehicle No *":
        data["Vehicle No *"] = new_val
        data["Vehicle No"] = new_val
        data["vehno"] = new_val
    elif canonical_key == "valgoods":
        data["valgoods"] = new_val


async def enrich_ocr_result(
    data_dict: dict[str, Any],
    *,
    manual_fields: set[str] | None = None,
    config: EasyWayBillConfig | None = None,
    session_manager: EasyWayBillSessionManager | None = None,
    client: httpx.AsyncClient | None = None,
    requested_ewaybill_no: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Fetches Easy Way Bill details for the extracted 12-digit E-Way Bill number and
    directly overwrites every corresponding field when the API provides a valid,
    non-empty value (regardless of whether OCR had the same value).

    Preserves all OCR values if the API fails or an API field is missing/empty/invalid.
    Never modifies `grdt *` (LR Date), `Valid Up to *` (Driver DL), or `Customer Name *`.
    """
    working = dict(data_dict or {})
    manual_set = set(manual_fields or ())
    cfg = config or load_ewaybill_config()

    raw_ewb = (
        requested_ewaybill_no
        if requested_ewaybill_no is not None
        else (working.get("ewaybillno") or working.get("EwayBillNo") or "")
    )
    ewb_no, ewb_err = normalize_ewaybill_no(raw_ewb)

    if not cfg.enabled:
        print(f"[EasyWayBill] Skipped lookup (EWAYBILL_ENABLED=false, ewb={ewb_no or 'none'})")
        return working, build_enrichment_meta("disabled", ewaybill_no=ewb_no)
    if ewb_err == "missing_number":
        print("[EasyWayBill] Skipped lookup (no E-Way Bill number extracted from LR)")
        return working, build_enrichment_meta("missing_number")
    if ewb_err == "invalid_number":
        print(f"[EasyWayBill] Skipped lookup (invalid/multiple E-Way Bill number: {str(raw_ewb)!r})")
        return working, build_enrichment_meta("invalid_number")
    if not has_configured_credentials(cfg):
        print(f"[EasyWayBill] Skipped API call (EWAYBILL_USERID or EWAYBILL_PASSWORD missing/placeholder in .env, ewb={ewb_no})")
        return working, build_enrichment_meta("auth_error", ewaybill_no=ewb_no)

    print(f"[EasyWayBill] Starting lookup for E-Way Bill No: {ewb_no}")

    context = {
        "cngrgstno *": working.get("cngrgstno *") or working.get("cngrgstno") or "",
        "cngegstno *": working.get("cngegstno *") or working.get("cngegstno") or "",
        "Customer Name *": working.get("Customer Name *") or working.get("Customer") or "",
        "cngr *": working.get("cngr *") or working.get("cngr") or "",
    }
    fetch_res = await fetch_ewaybill_details(
        ewb_no,
        config=cfg,
        session_manager=session_manager,
        client=client,
        context=context,
    )
    if not fetch_res.get("ok"):
        return working, build_enrichment_meta(
            fetch_res.get("status", "server_error"),
            ewaybill_no=ewb_no,
        )

    ewb_data = fetch_res["ewb_data"]

    # Normalize E-Way Bill No cleanly to confirmed 12-digit string unless manually locked
    if "ewaybillno" not in manual_set:
        _apply_field_aliases(working, "ewaybillno", ewb_no)

    candidate_fields: dict[str, str] = {}

    ewb_date_fmt = _parse_api_date_ddmmyyyy(ewb_data.get("ewbDate"), validate_ewb_range=True)
    if ewb_date_fmt:
        candidate_fields["ewaybilldt"] = ewb_date_fmt

    ewb_valid_fmt = _parse_api_date_ddmmyyyy(ewb_data.get("validUpto"), validate_ewb_range=True)
    if ewb_valid_fmt:
        candidate_fields["Valid Upto"] = ewb_valid_fmt

    cngr_addr = format_party_address(
        ewb_data.get("fromTrdName"),
        ewb_data.get("fromAddr1"),
        ewb_data.get("fromAddr2"),
        ewb_data.get("fromPlace"),
        ewb_data.get("fromPincode"),
    )
    if cngr_addr:
        candidate_fields["cngr *"] = cngr_addr

    cngr_gst = _clean_gstin(ewb_data.get("fromGstin"))
    if cngr_gst:
        candidate_fields["cngrgstno *"] = cngr_gst

    cnge_addr = format_party_address(
        ewb_data.get("toTrdName"),
        ewb_data.get("toAddr1"),
        ewb_data.get("toAddr2"),
        ewb_data.get("toPlace"),
        ewb_data.get("toPincode"),
    )
    if cnge_addr:
        candidate_fields["cnge *"] = cnge_addr

    cnge_gst = _clean_gstin(ewb_data.get("toGstin"))
    if cnge_gst:
        candidate_fields["cngegstno *"] = cnge_gst

    if str(ewb_data.get("docType") or "").strip().upper() == "INV":
        doc_no = _clean_text(ewb_data.get("docNo"))
        if doc_no:
            candidate_fields["invoiceno"] = doc_no
        doc_dt = _parse_api_date_ddmmyyyy(ewb_data.get("docDate"), validate_ewb_range=True)
        if doc_dt:
            candidate_fields["invoiedt"] = doc_dt

    veh_no = _extract_current_vehicle_no(ewb_data)
    if veh_no:
        candidate_fields["Vehicle No *"] = veh_no

    valgoods_val = _parse_positive_num_str(ewb_data.get("totInvValue")) or _parse_positive_num_str(
        ewb_data.get("totalValue")
    )
    if valgoods_val:
        candidate_fields["valgoods"] = valgoods_val

    updated_fields: list[str] = []
    api_field_values: dict[str, str] = {}
    has_manual_skips = False

    for field_key, api_val in candidate_fields.items():
        if not api_val:
            continue
        if field_key in manual_set:
            has_manual_skips = True
            continue
        _apply_field_aliases(working, field_key, api_val)
        updated_fields.append(field_key)
        api_field_values[field_key] = api_val

    if not updated_fields:
        final_status = "verified"
    elif has_manual_skips or not (
        candidate_fields.get("ewaybilldt") and candidate_fields.get("cngr *") and candidate_fields.get("cnge *")
    ):
        final_status = "partial_success"
    else:
        final_status = "success"

    print(f"[EasyWayBill] Enrichment complete: ewbNo={ewb_no}, status={final_status}, updated_fields={updated_fields}")
    return working, build_enrichment_meta(
        final_status,
        ewaybill_no=ewb_no,
        updated_fields=updated_fields,
        api_field_values=api_field_values,
    )
