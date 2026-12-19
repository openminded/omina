import csv
import io
import json
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.auth import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE,
    create_session_token,
    get_current_user,
    require_user,
    verify_credentials,
)
from app.config import get_settings
from app.integrations.customer_sync import (
    CustomerSyncError,
    enrich_onu_with_customer,
    load_customer_cache,
    sync_customers_from_api,
    test_customer_api_connection,
)
from app.poller.snmp_client import SNMPError, format_mac, snmp_get
from app.poller.worker import clean_snmp_str, format_uptime, poll_single_olt, poller_worker
from app.storage.crypto_storage import get_storage
from config.hioso_oids import SYSTEM_OIDS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_settings()
    poller_worker.start()
    yield
    await poller_worker.stop()


app = FastAPI(title="Omina - OLT Monitoring Administration", lifespan=lifespan)
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))


class OLTPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    region: str = Field(default="Umum", max_length=80)
    vendor: str = Field(default="HiOSO", max_length=50)
    model: str = Field(default="", max_length=60)
    pon_count: int = Field(default=0, ge=0, le=32)  # 0 = auto-detect
    max_onu_per_pon: int = Field(default=0, ge=0, le=256)  # 0 = ikut default global (2-PON: 80, 4-PON+: 60)
    pon_max_overrides: Dict[str, int] = Field(default_factory=dict)  # opsional per PON: {"PON-1": 50}
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(default=161, ge=1, le=65535)
    snmp_version: str = Field(default="2c")
    community: str = Field(default="public")
    v3_username: str = Field(default="")
    v3_security_level: str = Field(default="authPriv")
    v3_auth_protocol: str = Field(default="MD5")
    v3_auth_password: str = Field(default="")
    v3_priv_protocol: str = Field(default="DES")
    v3_priv_password: str = Field(default="")
    poll_interval: int = Field(default=180, ge=10, le=86400)
    active: bool = Field(default=True)


class AppSettingsPayload(BaseModel):
    global_poll_interval: int = Field(default=180, ge=15, le=86400)
    use_global_poll_interval: bool = Field(default=True)
    default_max_2pon: int = Field(default=80, ge=1, le=256)
    default_max_4pon: int = Field(default=60, ge=1, le=256)
    rx_warn: float = Field(default=-25.0, ge=-45.0, le=0.0)
    rx_crit: float = Field(default=-27.0, ge=-45.0, le=0.0)
    customer_api_url: str = Field(default="", max_length=500)
    customer_api_token: str = Field(default="", max_length=500)


class CustomerSyncPayload(BaseModel):
    customer_api_url: Optional[str] = None
    customer_api_token: Optional[str] = None


def _app_settings_file() -> str:
    return os.path.join(get_settings().DATA_DIR, "app_settings.enc.json")


def _load_app_settings() -> Dict[str, Any]:
    env_cfg = get_settings()
    defaults = {
        "global_poll_interval": max(int(env_cfg.DEFAULT_POLL_INTERVAL or 180), 15),
        "use_global_poll_interval": True,
        "default_max_2pon": 80,
        "default_max_4pon": 60,
        "rx_warn": env_cfg.RX_POWER_WARNING,
        "rx_crit": env_cfg.RX_POWER_CRITICAL,
        "customer_api_url": env_cfg.CUSTOMER_API_URL,
        "customer_api_token": env_cfg.CUSTOMER_API_TOKEN,
    }
    saved = get_storage().read_json(_app_settings_file(), default={}) or {}
    return {**defaults, **saved}


def _mask_app_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    masked = dict(cfg)
    if masked.get("customer_api_token"):
        masked["customer_api_token"] = "••••••"
    return masked


def _save_app_settings(data: Dict[str, Any]) -> None:
    get_storage().write_json(_app_settings_file(), data)


def _brand_context() -> Dict[str, Any]:
    settings = get_settings()
    app_cfg = _load_app_settings()
    # Migrate legacy default APP_NAME from old .env files cleanly to Omina
    app_name = "Omina" if settings.APP_NAME.strip() in ("", "HiOSO OLT Monitor") else settings.APP_NAME
    return {
        "app_name": app_name,
        "app_subtitle": settings.APP_SUBTITLE or "OLT Monitoring Administration",
        "rx_warn": app_cfg["rx_warn"],
        "rx_crit": app_cfg["rx_crit"],
    }


def _olts_file() -> str:
    return os.path.join(get_settings().DATA_DIR, "olts.enc.json")


def _snap_file(olt_id: str) -> str:
    return os.path.join(get_settings().DATA_DIR, "snapshots", f"{olt_id}.enc.json")


def _load_olts() -> List[Dict[str, Any]]:
    return get_storage().read_json(_olts_file(), default=[]) or []


def _save_olts(olts: List[Dict[str, Any]]) -> None:
    get_storage().write_json(_olts_file(), olts)


def _mask_olt(olt: Dict[str, Any]) -> Dict[str, Any]:
    masked = dict(olt)
    masked["region"] = (masked.get("region") or "").strip() or "Umum"
    masked.setdefault("vendor", "HiOSO")
    masked.setdefault("model", "")
    masked.setdefault("pon_count", 0)
    masked.setdefault("max_onu_per_pon", 0)
    masked.setdefault("pon_max_overrides", {})
    if masked.get("community"):
        masked["community"] = "••••••"
    if masked.get("v3_auth_password"):
        masked["v3_auth_password"] = "••••••"
    if masked.get("v3_priv_password"):
        masked["v3_priv_password"] = "••••••"
    return masked


def _resolve_max_onu_per_pon(pon_count: int, custom_max: int = 0, app_cfg: Optional[Dict[str, Any]] = None) -> int:
    """Default optimal capacity per PON to keep latency low: 80/PON for 2-PON, 60/PON for 4-PON+ (editable)."""
    if custom_max and custom_max > 0:
        return custom_max
    cfg = app_cfg or _load_app_settings()
    return int(cfg.get("default_max_2pon", 80)) if pon_count <= 2 else int(cfg.get("default_max_4pon", 60))


def _detect_model_and_pons(olt: Dict[str, Any], snap: Dict[str, Any]) -> Dict[str, Any]:
    sys_info = snap.get("system", {}) or {}
    sys_descr = clean_snmp_str(sys_info.get("sys_descr", ""))
    pon_ports = snap.get("pon_ports", []) or []
    onus = snap.get("onus", []) or []

    # Detect model name
    model = (olt.get("model") or "").strip()
    if not model and sys_descr and sys_descr.lower() not in ("unknown", "none", "n/a", "-"):
        m = re.search(r"(HA\d{4}[A-Z0-9]*|730[248]|FD\d{4}[A-Z0-9]*|V\d{4}[A-Z0-9]*|C\d{3,4})", sys_descr, re.I)
        if m:
            tok = m.group(1).upper()
            model = f"HA{tok}" if tok.isdigit() else tok
        else:
            first_tok = sys_descr.split()[0][:24]
            if first_tok.lower() not in ("unknown", "none", "linux", "epon"):
                model = first_tok

    # Detect PON port count
    pon_count = int(olt.get("pon_count") or 0)
    if pon_count <= 0:
        if pon_ports:
            pon_count = len(pon_ports)
        elif "7302" in model or "2PON" in model.upper():
            pon_count = 2
        elif "7308" in model or "8PON" in model.upper():
            pon_count = 8
        elif "7316" in model or "16PON" in model.upper():
            pon_count = 16
        else:
            # Infer max PON index from ONUs
            max_pon = 0
            for o in onus:
                m = re.search(r"(\d+)$", str(o.get("pon_port", "")))
                if m:
                    max_pon = max(max_pon, int(m.group(1)))
            if max_pon <= 2 and max_pon > 0:
                pon_count = 2
            elif max_pon <= 4:
                pon_count = 4
            elif max_pon <= 8:
                pon_count = 8
            else:
                pon_count = 16

    if not model:
        vendor_low = (olt.get("vendor") or "HiOSO").lower()
        if "hioso" in vendor_low and pon_count in (2, 4, 8):
            model = f"HA730{pon_count}"
        else:
            model = f"{pon_count}-PON OLT"

    return {"model": model, "pon_count": pon_count}


def _build_pon_summary(
    pon_count: int,
    pon_ports: List[Dict[str, Any]],
    onus: List[Dict[str, Any]],
    rx_warn: float,
    rx_crit: float,
    max_per_pon: int = 60,
    pon_overrides: Optional[Dict[str, int]] = None,
) -> List[Dict[str, Any]]:
    port_status_map: Dict[int, str] = {}
    port_name_map: Dict[int, str] = {}
    for idx_i, p in enumerate(pon_ports, start=1):
        m = re.search(r"(\d+)$", str(p.get("name", "")))
        pnum = int(m.group(1)) if m else idx_i
        port_status_map[pnum] = p.get("status", "Up")
        port_name_map[pnum] = p.get("name", f"PON-{pnum}")

    summary = []
    overrides = pon_overrides or {}
    base_cap = max(max_per_pon, 1)
    for i in range(1, max(pon_count, 1) + 1):
        label = f"PON-{i}"
        ov = overrides.get(label)
        cap = int(ov) if (ov and int(ov) > 0) else base_cap
        p_onus = [o for o in onus if o.get("pon_port") == label]
        total = len(p_onus)
        online = sum(1 for o in p_onus if o.get("status") == "Online")
        offline = total - online
        rx_vals = [o["rx_power"] for o in p_onus if o.get("rx_power") is not None]
        poor = sum(1 for v in rx_vals if v < rx_warn)
        crit = sum(1 for v in rx_vals if v < rx_crit)
        avg_rx = round(sum(rx_vals) / len(rx_vals), 2) if rx_vals else None
        inferred_status = port_status_map.get(i, "Up" if online > 0 else ("Down" if pon_ports else "Idle"))
        load_pct = round((total / cap) * 100, 1)
        if total >= cap or load_pct >= 95.0:
            cap_status = "overload"
        elif load_pct >= 80.0:
            cap_status = "warning"
        else:
            cap_status = "normal"

        summary.append({
            "pon_num": i,
            "pon_port": label,
            "hw_name": port_name_map.get(i, label),
            "status": inferred_status,
            "total": total,
            "online": online,
            "offline": offline,
            "poor_rx": poor,
            "crit_rx": crit,
            "avg_rx": avg_rx,
            "max_cap": cap,
            "load_pct": load_pct,
            "cap_status": cap_status,
        })
    return summary


def _compute_rx_distribution(onus: List[Dict[str, Any]], rx_warn: float, rx_crit: float) -> Dict[str, int]:
    dist = {"excellent": 0, "normal": 0, "warning": 0, "critical": 0, "na": 0}
    for o in onus:
        rx = o.get("rx_power")
        if rx is None:
            dist["na"] += 1
        elif rx < rx_crit:
            dist["critical"] += 1
        elif rx < rx_warn:
            dist["warning"] += 1
        elif rx >= -20.0:
            dist["excellent"] += 1
        else:
            dist["normal"] += 1
    return dist


# ---------------------------------------------------------------------------
# Auth & Page Routes
# ---------------------------------------------------------------------------
@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if get_current_user(request):
        return RedirectResponse(url="/", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request, "error": None, **_brand_context()})


@app.post("/login")
async def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    if not verify_credentials(username, password):
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "Username atau password salah.", **_brand_context()},
            status_code=401,
        )
    token = create_session_token(username)
    resp = RedirectResponse(url="/", status_code=302)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
    )
    return resp


@app.post("/logout")
async def logout():
    resp = RedirectResponse(url="/login", status_code=302)
    resp.delete_cookie(SESSION_COOKIE_NAME)
    return resp


@app.get("/", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    return templates.TemplateResponse(
        "dashboard.html",
        {"request": request, "user": user, **_brand_context()},
    )


@app.get("/olt/{olt_id}", response_class=HTMLResponse)
async def olt_detail_page(request: Request, olt_id: str):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    return templates.TemplateResponse(
        "olt_detail.html",
        {"request": request, "user": user, "olt_id": olt_id, **_brand_context()},
    )


# ---------------------------------------------------------------------------
# API Routes
# ---------------------------------------------------------------------------
@app.get("/api/settings")
async def api_get_settings(user: str = Depends(require_user)):
    return {"settings": _mask_app_settings(_load_app_settings())}


@app.put("/api/settings")
async def api_update_settings(payload: AppSettingsPayload, user: str = Depends(require_user)):
    existing = _load_app_settings()
    data = payload.model_dump()
    if data.get("customer_api_token") == "••••••":
        data["customer_api_token"] = existing.get("customer_api_token", "")
    _save_app_settings(data)
    return {"settings": _mask_app_settings(data)}


def _count_matched_onus(by_mac: Dict[str, Dict[str, Any]]) -> tuple[int, int]:
    storage = get_storage()
    olts = _load_olts()
    total_onus = 0
    matched_onus = 0
    for olt in olts:
        snap = storage.read_json(_snap_file(olt["id"]), default={}) or {}
        for onu in snap.get("onus", []) or []:
            total_onus += 1
            mac = format_mac(onu.get("mac", ""))
            if mac and mac in by_mac:
                matched_onus += 1
    return matched_onus, total_onus


@app.post("/api/customers/test")
async def api_test_customers(
    payload: Optional[CustomerSyncPayload] = None,
    user: str = Depends(require_user),
):
    cfg = _load_app_settings()
    url = (payload.customer_api_url if payload and payload.customer_api_url is not None else cfg.get("customer_api_url", "")).strip()
    token = payload.customer_api_token if (payload and payload.customer_api_token is not None) else cfg.get("customer_api_token", "")
    if token == "••••••":
        token = cfg.get("customer_api_token", "")

    try:
        res = await test_customer_api_connection(url, token)
    except CustomerSyncError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    matched_onus, total_onus = _count_matched_onus(res["by_mac"])
    return {
        "ok": True,
        "resolved_url": res["resolved_url"],
        "latency_ms": res["latency_ms"],
        "total_customers": res["total_customers"],
        "matched_onus": matched_onus,
        "total_onus": total_onus,
        "sample_names": res["sample_names"],
    }


@app.post("/api/customers/sync")
async def api_sync_customers(
    payload: Optional[CustomerSyncPayload] = None,
    user: str = Depends(require_user),
):
    cfg = _load_app_settings()
    url = (payload.customer_api_url if payload and payload.customer_api_url is not None else cfg.get("customer_api_url", "")).strip()
    token = payload.customer_api_token if (payload and payload.customer_api_token is not None) else cfg.get("customer_api_token", "")
    if token == "••••••":
        token = cfg.get("customer_api_token", "")

    # Persist URL if provided from quick modal sync
    if url and url != cfg.get("customer_api_url"):
        cfg["customer_api_url"] = url
        cfg["customer_api_token"] = token
        _save_app_settings(cfg)

    try:
        cache = await sync_customers_from_api(url, token)
    except CustomerSyncError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    matched_onus, total_onus = _count_matched_onus(cache.get("by_mac", {}))

    return {
        "ok": True,
        "total_customers": cache.get("total", 0),
        "matched_onus": matched_onus,
        "total_onus": total_onus,
        "last_synced": cache.get("last_synced"),
    }


@app.get("/api/summary")
async def api_summary(user: str = Depends(require_user)):
    app_cfg = _load_app_settings()
    rx_warn = float(app_cfg["rx_warn"])
    rx_crit = float(app_cfg["rx_crit"])
    storage = get_storage()
    olts = _load_olts()
    cust_cache = load_customer_cache()
    by_mac = cust_cache.get("by_mac", {})

    total_olts = len(olts)
    olts_up = 0
    olts_down = 0
    total_onus = 0
    onus_online = 0
    onus_offline = 0
    poor_rx_onus: List[Dict[str, Any]] = []
    all_onus: List[Dict[str, Any]] = []
    status_breakdown: Dict[str, int] = {"Online": 0, "Offline": 0, "LOS": 0, "Dying Gasp": 0, "Unknown": 0}
    per_olt_stats: List[Dict[str, Any]] = []
    congested_pon_count = 0
    overload_pon_count = 0
    regions_set = set()

    for olt in olts:
        region = (olt.get("region") or "").strip() or "Umum"
        regions_set.add(region)
        snap = storage.read_json(_snap_file(olt["id"]), default={}) or {}
        st = snap.get("status", "unknown")
        if st == "up":
            olts_up += 1
        elif st == "down":
            olts_down += 1

        olt_onus = snap.get("onus", []) or []
        olt_online = 0
        olt_poor = 0

        detected = _detect_model_and_pons(olt, snap)
        max_per_pon = _resolve_max_onu_per_pon(detected["pon_count"], int(olt.get("max_onu_per_pon") or 0), app_cfg)
        pon_sum = _build_pon_summary(
            detected["pon_count"],
            snap.get("pon_ports", []) or [],
            olt_onus,
            rx_warn,
            rx_crit,
            max_per_pon=max_per_pon,
            pon_overrides=olt.get("pon_max_overrides") or {},
        )
        for ps in pon_sum:
            if ps["cap_status"] == "overload":
                overload_pon_count += 1
                congested_pon_count += 1
            elif ps["cap_status"] == "warning":
                congested_pon_count += 1

        for onu in olt_onus:
            total_onus += 1
            onu_st = onu.get("status") or "Unknown"
            if onu_st == "Online":
                onus_online += 1
                olt_online += 1
            else:
                onus_offline += 1

            status_breakdown[onu_st] = status_breakdown.get(onu_st, 0) + 1

            enriched = enrich_onu_with_customer(
                {
                    **onu,
                    "olt_id": olt["id"],
                    "olt_name": olt["name"],
                    "olt_host": olt["host"],
                    "region": region,
                },
                by_mac,
            )
            all_onus.append(enriched)

            rx = onu.get("rx_power")
            if rx is not None and rx < rx_warn:
                olt_poor += 1
                poor_rx_onus.append(enriched)

        per_olt_stats.append({
            "olt_id": olt["id"],
            "name": olt["name"],
            "region": region,
            "status": st,
            "online": olt_online,
            "offline": len(olt_onus) - olt_online,
            "poor_rx": olt_poor,
        })

    poor_rx_onus.sort(key=lambda x: x.get("rx_power") or 0)
    rx_distribution = _compute_rx_distribution(all_onus, rx_warn, rx_crit)

    return {
        "total_olts": total_olts,
        "olts_up": olts_up,
        "olts_down": olts_down,
        "total_onus": total_onus,
        "onus_online": onus_online,
        "onus_offline": onus_offline,
        "poor_rx_count": len(poor_rx_onus),
        "poor_rx_onus": poor_rx_onus[:50],
        "congested_pon_count": congested_pon_count,
        "overload_pon_count": overload_pon_count,
        "regions": sorted(regions_set),
        "app_settings": _mask_app_settings(app_cfg),
        "customer_sync": {
            "total": cust_cache.get("total", 0),
            "last_synced": cust_cache.get("last_synced"),
            "matched_onus": sum(1 for o in all_onus if o.get("customer_matched")),
        },
        "status_breakdown": status_breakdown,
        "rx_distribution": rx_distribution,
        "per_olt_stats": per_olt_stats,
        "onus": all_onus,
    }


@app.get("/api/olts")
async def api_list_olts(user: str = Depends(require_user)):
    app_cfg = _load_app_settings()
    rx_warn = float(app_cfg["rx_warn"])
    rx_crit = float(app_cfg["rx_crit"])
    storage = get_storage()
    olts = _load_olts()
    cust_cache = load_customer_cache()
    by_mac = cust_cache.get("by_mac", {})
    result = []
    for olt in olts:
        snap = storage.read_json(_snap_file(olt["id"]), default={}) or {}
        onus = snap.get("onus", []) or []
        sys_info = snap.get("system", {}) or {}
        pon_ports = snap.get("pon_ports", []) or []
        uplink_ports = snap.get("uplink_ports", []) or []
        online_cnt = sum(1 for o in onus if o.get("status") == "Online")
        poor_cnt = sum(
            1 for o in onus
            if o.get("rx_power") is not None and o["rx_power"] < rx_warn
        )
        detected = _detect_model_and_pons(olt, snap)
        max_per_pon = _resolve_max_onu_per_pon(detected["pon_count"], int(olt.get("max_onu_per_pon") or 0), app_cfg)
        pon_summary = _build_pon_summary(
            detected["pon_count"],
            pon_ports,
            onus,
            rx_warn,
            rx_crit,
            max_per_pon=max_per_pon,
            pon_overrides=olt.get("pon_max_overrides") or {},
        )
        olt_capacity_total = sum(p["max_cap"] for p in pon_summary)
        olt_load_pct = round((len(onus) / max(olt_capacity_total, 1)) * 100, 1)
        congested_pons = sum(1 for p in pon_summary if p["cap_status"] in ("warning", "overload"))
        overload_pons = sum(1 for p in pon_summary if p["cap_status"] == "overload")

        item = _mask_olt(olt)
        use_global = bool(app_cfg.get("use_global_poll_interval", True))
        global_int = int(app_cfg.get("global_poll_interval", 180))
        olt_int = int(olt.get("poll_interval") or 0)
        item["effective_poll_interval"] = global_int if (use_global or olt_int <= 0) else olt_int
        item["detected_model"] = detected["model"]
        item["detected_pon_count"] = detected["pon_count"]
        item["effective_max_per_pon"] = max_per_pon
        item["olt_capacity_total"] = olt_capacity_total
        item["olt_load_pct"] = olt_load_pct
        item["congested_pon_count"] = congested_pons
        item["overload_pon_count"] = overload_pons
        item["status"] = snap.get("status", "pending")
        item["error"] = snap.get("error")
        item["last_polled"] = snap.get("last_polled")
        item["sys_name"] = clean_snmp_str(sys_info.get("sys_name", ""))
        item["sys_descr"] = clean_snmp_str(sys_info.get("sys_descr", ""))
        item["uptime"] = format_uptime(sys_info.get("uptime_raw") or sys_info.get("uptime"))
        item["onu_total"] = len(onus)
        item["onu_online"] = online_cnt
        item["onu_offline"] = len(onus) - online_cnt
        item["poor_rx_count"] = poor_cnt
        item["pon_summary"] = pon_summary
        item["uplink_ports"] = uplink_ports
        result.append(item)
    return {"olts": result}


@app.post("/api/olts")
async def api_create_olt(payload: OLTPayload, user: str = Depends(require_user)):
    olts = _load_olts()
    new_olt = payload.model_dump()
    new_olt["id"] = str(uuid.uuid4())[:8]
    olts.append(new_olt)
    _save_olts(olts)
    return {"olt": _mask_olt(new_olt)}


@app.put("/api/olts/{olt_id}")
async def api_update_olt(olt_id: str, payload: OLTPayload, user: str = Depends(require_user)):
    olts = _load_olts()
    for idx, existing in enumerate(olts):
        if existing["id"] == olt_id:
            updated = payload.model_dump()
            updated["id"] = olt_id
            for secret_field in ("community", "v3_auth_password", "v3_priv_password"):
                if not updated.get(secret_field) or updated[secret_field] == "••••••":
                    updated[secret_field] = existing.get(secret_field, "")
            olts[idx] = updated
            _save_olts(olts)
            return {"olt": _mask_olt(updated)}
    raise HTTPException(status_code=404, detail="OLT not found")


@app.delete("/api/olts/{olt_id}")
async def api_delete_olt(olt_id: str, user: str = Depends(require_user)):
    olts = _load_olts()
    new_olts = [o for o in olts if o["id"] != olt_id]
    if len(new_olts) == len(olts):
        raise HTTPException(status_code=404, detail="OLT not found")
    _save_olts(new_olts)
    get_storage().delete_file(_snap_file(olt_id))
    return {"deleted": olt_id}


@app.post("/api/olts/test")
async def api_test_olt(payload: OLTPayload, user: str = Depends(require_user)):
    try:
        res = await snmp_get(payload.model_dump(), [SYSTEM_OIDS["sysName"], SYSTEM_OIDS["sysUpTime"]])
        return {
            "ok": True,
            "sys_name": clean_snmp_str(res.get(SYSTEM_OIDS["sysName"], "")),
            "uptime": format_uptime(res.get(SYSTEM_OIDS["sysUpTime"], "")),
        }
    except SNMPError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.post("/api/olts/sync-all")
async def api_force_sync_all(user: str = Depends(require_user)):
    olts = _load_olts()
    result = await poller_worker.force_sync_all(olts)
    return result


@app.post("/api/olts/{olt_id}/poll")
async def api_poll_olt_now(olt_id: str, user: str = Depends(require_user)):
    olts = _load_olts()
    target = next((o for o in olts if o["id"] == olt_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="OLT not found")
    snap = await poll_single_olt(target, full_ddm=True)
    return {"snapshot": snap}


@app.get("/api/olts/{olt_id}/detail")
async def api_olt_detail(olt_id: str, user: str = Depends(require_user)):
    app_cfg = _load_app_settings()
    rx_warn = float(app_cfg["rx_warn"])
    rx_crit = float(app_cfg["rx_crit"])
    olts = _load_olts()
    target = next((o for o in olts if o["id"] == olt_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="OLT not found")
    snap = get_storage().read_json(_snap_file(olt_id), default={}) or {}
    sys_info = dict(snap.get("system", {}) or {})
    sys_info["sys_name"] = clean_snmp_str(sys_info.get("sys_name", ""))
    sys_info["sys_descr"] = clean_snmp_str(sys_info.get("sys_descr", ""))
    sys_info["uptime"] = format_uptime(sys_info.get("uptime_raw") or sys_info.get("uptime"))
    snap["system"] = sys_info

    cust_cache = load_customer_cache()
    by_mac = cust_cache.get("by_mac", {})
    onus = [enrich_onu_with_customer(o, by_mac) for o in (snap.get("onus", []) or [])]
    snap["onus"] = onus
    pon_ports = snap.get("pon_ports", []) or []
    detected = _detect_model_and_pons(target, snap)
    max_per_pon = _resolve_max_onu_per_pon(detected["pon_count"], int(target.get("max_onu_per_pon") or 0), app_cfg)
    pon_summary = _build_pon_summary(
        detected["pon_count"],
        pon_ports,
        onus,
        rx_warn,
        rx_crit,
        max_per_pon=max_per_pon,
        pon_overrides=target.get("pon_max_overrides") or {},
    )
    rx_distribution = _compute_rx_distribution(onus, rx_warn, rx_crit)
    olt_capacity_total = sum(p["max_cap"] for p in pon_summary)

    masked_olt = _mask_olt(target)
    masked_olt["detected_model"] = detected["model"]
    masked_olt["detected_pon_count"] = detected["pon_count"]
    masked_olt["effective_max_per_pon"] = max_per_pon
    masked_olt["olt_capacity_total"] = olt_capacity_total
    masked_olt["olt_load_pct"] = round((len(onus) / max(olt_capacity_total, 1)) * 100, 1)

    return {
        "olt": masked_olt,
        "snapshot": snap,
        "pon_summary": pon_summary,
        "rx_distribution": rx_distribution,
        "customer_sync": {
            "total": cust_cache.get("total", 0),
            "last_synced": cust_cache.get("last_synced"),
            "matched_onus": sum(1 for o in onus if o.get("customer_matched")),
        },
    }


@app.get("/api/export")
async def api_export(
    fmt: str = Query("csv", pattern="^(csv|json)$"),
    olt_id: Optional[str] = Query(None),
    user: str = Depends(require_user),
):
    storage = get_storage()
    olts = _load_olts()
    cust_cache = load_customer_cache()
    by_mac = cust_cache.get("by_mac", {})
    if olt_id:
        olts = [o for o in olts if o["id"] == olt_id]
        if not olts:
            raise HTTPException(status_code=404, detail="OLT not found")

    rows: List[Dict[str, Any]] = []
    for olt in olts:
        snap = storage.read_json(_snap_file(olt["id"]), default={}) or {}
        for raw_onu in snap.get("onus", []):
            onu = enrich_onu_with_customer(raw_onu, by_mac)
            rows.append({
                "region": (olt.get("region") or "").strip() or "Umum",
                "olt_name": olt["name"],
                "olt_host": olt["host"],
                "pon_port": onu.get("pon_port", ""),
                "index": onu.get("index", ""),
                "mac": onu.get("mac", ""),
                "olt_onu_name": onu.get("olt_name_raw", ""),
                "pelanggan_terdaftar": onu.get("customer_name", ""),
                "pppoe_user": onu.get("customer_pppoe", ""),
                "customer_phone": onu.get("customer_phone", ""),
                "customer_address": onu.get("customer_address", ""),
                "status": onu.get("status", ""),
                "rx_power_dbm": onu.get("rx_power", ""),
                "tx_power_dbm": onu.get("tx_power", ""),
                "temperature_c": onu.get("temperature", ""),
                "voltage_v": onu.get("voltage", ""),
                "distance_m": onu.get("distance", ""),
                "last_down_time": onu.get("last_down_time", ""),
                "last_down_cause": onu.get("last_down_cause", ""),
            })

    filename_prefix = f"omina_onus_{olt_id}" if olt_id else "omina_onus_global"
    if fmt == "json":
        content = json.dumps(rows, indent=2, ensure_ascii=False)
        return StreamingResponse(
            io.BytesIO(content.encode("utf-8")),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{filename_prefix}.json"'},
        )

    output = io.StringIO()
    fieldnames = [
        "region", "olt_name", "olt_host", "pon_port", "index", "mac",
        "olt_onu_name", "pelanggan_terdaftar",
        "pppoe_user", "customer_phone", "customer_address",
        "status", "rx_power_dbm", "tx_power_dbm", "temperature_c",
        "voltage_v", "distance_m", "last_down_time", "last_down_cause",
    ]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename_prefix}.csv"'},
    )
