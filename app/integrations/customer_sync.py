import asyncio
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.poller.snmp_client import format_mac
from app.storage.crypto_storage import get_storage

logger = logging.getLogger("omina.customer_sync")

DEFAULT_INTEGRATION_PATH = "/api/integrations/omina/customers?onlyWithCallerId=true"


def normalize_customer_api_url(raw_url: str) -> str:
    """
    Accept either:
      - Full URL (IP or domain): http://192.168.27.200:3001/api/integrations/omina/customers?onlyWithCallerId=true
      - Base IP or Domain: http://127.0.0.1:3001, https://billing.domain.com, 192.168.27.200:3001, billing.domain.com
    Auto-adds scheme and default Omina integration path when only base host/domain is given.
    """
    u = (raw_url or "").strip()
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        # Use http:// for localhost or raw IPv4, https:// for domain names
        host_part = u.split("/")[0].split(":")[0].lower()
        is_local_or_ip = host_part == "localhost" or bool(re.match(r"^\d{1,3}(\.\d{1,3}){3}$", host_part))
        u = ("http://" if is_local_or_ip else "https://") + u

    parsed = urllib.parse.urlsplit(u)
    if parsed.path in ("", "/"):
        u = u.rstrip("/") + DEFAULT_INTEGRATION_PATH
    return u


class CustomerSyncError(Exception):
    """Raised when fetching or parsing the external Customer API fails."""


def _customers_file() -> str:
    return os.path.join(get_settings().DATA_DIR, "customers.enc.json")


def load_customer_cache() -> Dict[str, Any]:
    """Return encrypted customer cache: {'by_mac': {...}, 'last_synced': ..., 'total': ...}."""
    data = get_storage().read_json(_customers_file(), default=None)
    if not isinstance(data, dict):
        return {"by_mac": {}, "last_synced": None, "total": 0, "source_url": ""}
    data.setdefault("by_mac", {})
    data.setdefault("last_synced", None)
    data.setdefault("total", len(data["by_mac"]))
    return data


def _pick_first(obj: Dict[str, Any], keys: tuple) -> str:
    for k in keys:
        val = obj.get(k)
        if val is not None and str(val).strip() not in ("", "null", "None", "-"):
            return str(val).strip()
    return ""


def _normalize_customer_record(raw_mac: str, rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    mac_candidate = raw_mac or _pick_first(
        rec, ("caller_id", "callerId", "mac", "onu_mac", "mac_address", "macAddress", "sn_mac")
    )
    mac = format_mac(mac_candidate)
    if not mac or len(mac) < 12:
        return None

    name = _pick_first(
        rec,
        (
            "name",
            "customer_name",
            "customerName",
            "full_name",
            "fullName",
            "fullname",
            "nama",
            "nama_pelanggan",
            "client_name",
            "pppoe_username",
            "username",
        ),
    )
    pppoe = _pick_first(rec, ("pppoe_username", "pppoeUser", "pppoe_user", "username", "ppp_user", "account"))
    phone = _pick_first(rec, ("phone", "phone_number", "no_hp", "whatsapp", "wa", "telp", "mobile"))
    address = _pick_first(rec, ("address", "alamat", "location", "area", "region"))
    package = _pick_first(rec, ("package", "package_name", "profile", "paket", "plan", "service"))
    last_disconnect = _pick_first(
        rec,
        (
            "last_disconnect",
            "last_disconnected_at",
            "lastDisconnect",
            "lastDisconnectedAt",
            "last_logged_out",
            "lastLoggedOut",
            "last_logout",
            "last_offline",
            "last_offline_at",
            "disconnected_at",
            "last_down_time",
            "last_down",
            "last_seen",
            "lastSeen",
        ),
    )
    status = _pick_first(rec, ("status", "connection_status", "online_status", "ppp_status"))

    return {
        "mac": mac,
        "name": name or pppoe or mac,
        "pppoe_user": pppoe,
        "phone": phone,
        "address": address,
        "package": package,
        "last_disconnect": last_disconnect,
        "status": status,
    }


def _extract_by_mac(payload: Any) -> Dict[str, Dict[str, Any]]:
    by_mac: Dict[str, Dict[str, Any]] = {}

    if isinstance(payload, dict):
        # 1. Preferred format: payload["by_mac"] or payload["data"]["by_mac"]
        by_mac_src = payload.get("by_mac")
        if by_mac_src is None and isinstance(payload.get("data"), dict):
            by_mac_src = payload["data"].get("by_mac")

        if isinstance(by_mac_src, dict):
            for mac_key, rec in by_mac_src.items():
                if isinstance(rec, dict):
                    norm = _normalize_customer_record(mac_key, rec)
                    if norm:
                        by_mac[norm["mac"]] = norm
                elif isinstance(rec, str) and rec.strip():
                    mac = format_mac(mac_key)
                    if len(mac) >= 12:
                        by_mac[mac] = {
                            "mac": mac,
                            "name": rec.strip(),
                            "pppoe_user": "",
                            "phone": "",
                            "address": "",
                            "package": "",
                            "last_disconnect": "",
                            "status": "",
                        }

        # 2. Also scan list containers (customers / data / items / rows)
        list_src: Optional[List[Any]] = None
        for key in ("customers", "data", "items", "rows", "results"):
            val = payload.get(key)
            if isinstance(val, list):
                list_src = val
                break
            if isinstance(val, dict) and isinstance(val.get("customers"), list):
                list_src = val["customers"]
                break

        if list_src:
            for item in list_src:
                if isinstance(item, dict):
                    norm = _normalize_customer_record("", item)
                    if norm and norm["mac"] not in by_mac:
                        by_mac[norm["mac"]] = norm

    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                norm = _normalize_customer_record("", item)
                if norm:
                    by_mac[norm["mac"]] = norm

    return by_mac


def _fetch_json_sync(url: str, token: str = "", timeout: int = 15) -> Any:
    headers = {
        "Accept": "application/json",
        "User-Agent": "Omina-OLT-Monitor/1.0",
    }
    tok = (token or "").strip()
    if tok:
        headers["Authorization"] = tok if tok.lower().startswith("bearer ") else f"Bearer {tok}"
        headers["X-API-Key"] = tok

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        raise CustomerSyncError(f"HTTP {exc.code}: {exc.reason} {err_body}".strip()) from exc
    except urllib.error.URLError as exc:
        raise CustomerSyncError(f"Tidak dapat terhubung ke API Customer: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise CustomerSyncError(f"Respon API Customer bukan JSON valid: {exc}") from exc
    except Exception as exc:
        raise CustomerSyncError(f"Gagal sync API Customer: {exc}") from exc


async def test_customer_api_connection(url: str, token: str = "", timeout: int = 10) -> Dict[str, Any]:
    """Test reachability and JSON format of external Customer API without saving cache."""
    clean_url = normalize_customer_api_url(url)
    if not clean_url:
        raise CustomerSyncError("URL / Domain / IP API Customer belum diisi.")

    started = time.monotonic()
    payload = await asyncio.to_thread(_fetch_json_sync, clean_url, token, timeout)
    latency_ms = int((time.monotonic() - started) * 1000)
    by_mac = _extract_by_mac(payload)
    sample_names = [rec["name"] for rec in list(by_mac.values())[:3] if rec.get("name")]

    return {
        "resolved_url": clean_url,
        "latency_ms": latency_ms,
        "total_customers": len(by_mac),
        "by_mac": by_mac,
        "sample_names": sample_names,
    }


async def sync_customers_from_api(url: str, token: str = "", timeout: int = 15) -> Dict[str, Any]:
    """Manually fetch customer data from external ISP/Billing API (IP or Domain) and save encrypted cache."""
    clean_url = normalize_customer_api_url(url)
    if not clean_url:
        raise CustomerSyncError("URL / Domain / IP API Customer belum diisi. Atur terlebih dahulu di ⚙ Pengaturan.")

    payload = await asyncio.to_thread(_fetch_json_sync, clean_url, token, timeout)
    by_mac = _extract_by_mac(payload)
    now_iso = datetime.now(timezone.utc).isoformat()

    cache_data = {
        "by_mac": by_mac,
        "total": len(by_mac),
        "last_synced": now_iso,
        "source_url": clean_url,
    }
    get_storage().write_json(_customers_file(), cache_data)
    logger.info("Synced %d customers from %s", len(by_mac), clean_url)
    return cache_data


def enrich_onu_with_customer(onu: Dict[str, Any], by_mac: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Attach customer name & last disconnect metadata to an ONU dictionary by MAC address."""
    enriched = dict(onu)
    mac = format_mac(enriched.get("mac", ""))
    cust = by_mac.get(mac) if mac else None

    olt_raw_name = enriched.get("name", "")
    enriched["olt_name_raw"] = olt_raw_name

    if cust:
        enriched["customer_matched"] = True
        enriched["customer_name"] = cust.get("name", "")
        enriched["name"] = cust.get("name") or olt_raw_name
        enriched["customer_pppoe"] = cust.get("pppoe_user", "")
        enriched["customer_phone"] = cust.get("phone", "")
        enriched["customer_address"] = cust.get("address", "")
        enriched["customer_package"] = cust.get("package", "")
        enriched["customer_status"] = cust.get("status", "")
        enriched["customer_last_disconnect"] = cust.get("last_disconnect", "")
        # Prefer Customer API last_disconnect if OLT/poller doesn't have one (or keep both)
        if not enriched.get("last_down_time") and cust.get("last_disconnect"):
            enriched["last_down_time"] = cust["last_disconnect"]
            if not enriched.get("last_down_cause"):
                enriched["last_down_cause"] = "API Customer"
    else:
        enriched["customer_matched"] = False
        enriched["customer_name"] = ""
        enriched["customer_pppoe"] = ""
        enriched["customer_phone"] = ""
        enriched["customer_address"] = ""
        enriched["customer_package"] = ""
        enriched["customer_status"] = ""
        enriched["customer_last_disconnect"] = ""

    return enriched
