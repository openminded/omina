import csv
import io
import json
import logging
import os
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
from app.poller.snmp_client import SNMPError, snmp_get
from app.poller.worker import poll_single_olt, poller_worker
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


app = FastAPI(title="HiOSO EPON Multi-OLT Monitor", lifespan=lifespan)
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))


class OLTPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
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
    poll_interval: int = Field(default=60, ge=10, le=86400)
    active: bool = Field(default=True)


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
    if masked.get("community"):
        masked["community"] = "••••••"
    if masked.get("v3_auth_password"):
        masked["v3_auth_password"] = "••••••"
    if masked.get("v3_priv_password"):
        masked["v3_priv_password"] = "••••••"
    return masked


# ---------------------------------------------------------------------------
# Auth & Page Routes
# ---------------------------------------------------------------------------
@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if get_current_user(request):
        return RedirectResponse(url="/", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request, "error": None})


@app.post("/login")
async def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    if not verify_credentials(username, password):
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "Username atau password salah."},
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
    settings = get_settings()
    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "user": user,
            "app_name": settings.APP_NAME,
            "rx_warn": settings.RX_POWER_WARNING,
            "rx_crit": settings.RX_POWER_CRITICAL,
        },
    )


@app.get("/olt/{olt_id}", response_class=HTMLResponse)
async def olt_detail_page(request: Request, olt_id: str):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    settings = get_settings()
    return templates.TemplateResponse(
        "olt_detail.html",
        {
            "request": request,
            "user": user,
            "olt_id": olt_id,
            "app_name": settings.APP_NAME,
            "rx_warn": settings.RX_POWER_WARNING,
            "rx_crit": settings.RX_POWER_CRITICAL,
        },
    )


# ---------------------------------------------------------------------------
# API Routes
# ---------------------------------------------------------------------------
@app.get("/api/summary")
async def api_summary(user: str = Depends(require_user)):
    settings = get_settings()
    storage = get_storage()
    olts = _load_olts()

    total_olts = len(olts)
    olts_up = 0
    olts_down = 0
    total_onus = 0
    onus_online = 0
    onus_offline = 0
    poor_rx_onus: List[Dict[str, Any]] = []
    all_onus: List[Dict[str, Any]] = []

    for olt in olts:
        snap = storage.read_json(_snap_file(olt["id"]), default={}) or {}
        st = snap.get("status", "unknown")
        if st == "up":
            olts_up += 1
        elif st == "down":
            olts_down += 1

        for onu in snap.get("onus", []):
            total_onus += 1
            if onu.get("status") == "Online":
                onus_online += 1
            else:
                onus_offline += 1

            enriched = {
                **onu,
                "olt_id": olt["id"],
                "olt_name": olt["name"],
                "olt_host": olt["host"],
            }
            all_onus.append(enriched)

            rx = onu.get("rx_power")
            if rx is not None and rx < settings.RX_POWER_WARNING:
                poor_rx_onus.append(enriched)

    poor_rx_onus.sort(key=lambda x: x.get("rx_power") or 0)

    return {
        "total_olts": total_olts,
        "olts_up": olts_up,
        "olts_down": olts_down,
        "total_onus": total_onus,
        "onus_online": onus_online,
        "onus_offline": onus_offline,
        "poor_rx_count": len(poor_rx_onus),
        "poor_rx_onus": poor_rx_onus[:50],
        "onus": all_onus,
    }


@app.get("/api/olts")
async def api_list_olts(user: str = Depends(require_user)):
    storage = get_storage()
    olts = _load_olts()
    result = []
    for olt in olts:
        snap = storage.read_json(_snap_file(olt["id"]), default={}) or {}
        onus = snap.get("onus", [])
        online_cnt = sum(1 for o in onus if o.get("status") == "Online")
        item = _mask_olt(olt)
        item["status"] = snap.get("status", "pending")
        item["error"] = snap.get("error")
        item["last_polled"] = snap.get("last_polled")
        item["sys_name"] = snap.get("system", {}).get("sys_name", "")
        item["uptime"] = snap.get("system", {}).get("uptime", "")
        item["onu_total"] = len(onus)
        item["onu_online"] = online_cnt
        item["onu_offline"] = len(onus) - online_cnt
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
            # Preserve existing secrets if masked or left blank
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
            "sys_name": res.get(SYSTEM_OIDS["sysName"], ""),
            "uptime": res.get(SYSTEM_OIDS["sysUpTime"], ""),
        }
    except SNMPError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.post("/api/olts/{olt_id}/poll")
async def api_poll_olt_now(olt_id: str, user: str = Depends(require_user)):
    olts = _load_olts()
    target = next((o for o in olts if o["id"] == olt_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="OLT not found")
    snap = await poll_single_olt(target)
    return {"snapshot": snap}


@app.get("/api/olts/{olt_id}/detail")
async def api_olt_detail(olt_id: str, user: str = Depends(require_user)):
    olts = _load_olts()
    target = next((o for o in olts if o["id"] == olt_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="OLT not found")
    snap = get_storage().read_json(_snap_file(olt_id), default={}) or {}
    return {
        "olt": _mask_olt(target),
        "snapshot": snap,
    }


@app.get("/api/export")
async def api_export(
    fmt: str = Query("csv", pattern="^(csv|json)$"),
    olt_id: Optional[str] = Query(None),
    user: str = Depends(require_user),
):
    storage = get_storage()
    olts = _load_olts()
    if olt_id:
        olts = [o for o in olts if o["id"] == olt_id]
        if not olts:
            raise HTTPException(status_code=404, detail="OLT not found")

    rows: List[Dict[str, Any]] = []
    for olt in olts:
        snap = storage.read_json(_snap_file(olt["id"]), default={}) or {}
        for onu in snap.get("onus", []):
            rows.append({
                "olt_name": olt["name"],
                "olt_host": olt["host"],
                "pon_port": onu.get("pon_port", ""),
                "index": onu.get("index", ""),
                "mac": onu.get("mac", ""),
                "name": onu.get("name", ""),
                "status": onu.get("status", ""),
                "rx_power_dbm": onu.get("rx_power", ""),
                "tx_power_dbm": onu.get("tx_power", ""),
                "temperature_c": onu.get("temperature", ""),
                "voltage_v": onu.get("voltage", ""),
                "distance_m": onu.get("distance", ""),
                "last_down_time": onu.get("last_down_time", ""),
                "last_down_cause": onu.get("last_down_cause", ""),
            })

    filename_prefix = f"hioso_onus_{olt_id}" if olt_id else "hioso_onus_global"
    if fmt == "json":
        content = json.dumps(rows, indent=2, ensure_ascii=False)
        return StreamingResponse(
            io.BytesIO(content.encode("utf-8")),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{filename_prefix}.json"'},
        )

    output = io.StringIO()
    fieldnames = [
        "olt_name", "olt_host", "pon_port", "index", "mac", "name",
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
