import asyncio
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from app.config import get_settings
from app.poller.snmp_client import SNMPError, format_mac, snmp_get, snmp_walk
from app.storage.crypto_storage import get_storage
from config.hioso_oids import (
    BULK_REPETITIONS,
    DDM_EXTRA_EVERY_N_POLLS,
    DDM_EXTRA_KEYS,
    FAST_BULK_KEYS,
    INTER_WALK_DELAY,
    OLT_HEALTH_OIDS,
    ONU_STATUS_MAP,
    ONU_TABLE_OIDS,
    OPTICAL_SCALE,
    PON_PORT_OIDS,
    SYSTEM_OIDS,
)

logger = logging.getLogger("omina.poller")

# Prevent overlapping polls to the same OLT (crucial for embedded OLT CPUs)
_olt_poll_locks: Dict[str, asyncio.Lock] = {}
_olt_poll_counts: Dict[str, int] = {}


def _get_olt_lock(olt_id: str) -> asyncio.Lock:
    if olt_id not in _olt_poll_locks:
        _olt_poll_locks[olt_id] = asyncio.Lock()
    return _olt_poll_locks[olt_id]


def clean_snmp_str(val: Optional[str]) -> str:
    if not val:
        return ""
    s = str(val).strip()
    s = s.replace('\\"', '"').strip('"').strip()
    return s


def format_uptime(raw: Optional[str]) -> str:
    """
    Convert SNMP sysUpTime strings to crisp human-readable uptime (e.g. '10d 19h 01m').
    """
    if not raw:
        return "-"
    s = str(raw).strip()

    m = re.match(r"^(\d+):(\d+):(\d+):(\d+)(?:\.\d+)?$", s)
    if m:
        d, h, mi, sec = (int(x) for x in m.groups())
        if d > 0:
            return f"{d}d {h}h {mi:02d}m"
        if h > 0:
            return f"{h}h {mi:02d}m"
        return f"{mi}m {sec:02d}s"

    m = re.search(r"(?:(\d+)\s+days?,\s*)?(\d+):(\d+):(\d+)", s)
    if m:
        d = int(m.group(1) or 0)
        h, mi, sec = int(m.group(2)), int(m.group(3)), int(m.group(4))
        if d > 0:
            return f"{d}d {h}h {mi:02d}m"
        if h > 0:
            return f"{h}h {mi:02d}m"
        return f"{mi}m {sec:02d}s"

    if s.isdigit():
        total_sec = int(s) // 100
        d, rem = divmod(total_sec, 86400)
        h, rem = divmod(rem, 3600)
        mi, sec = divmod(rem, 60)
        if d > 0:
            return f"{d}d {h}h {mi:02d}m"
        if h > 0:
            return f"{h}h {mi:02d}m"
        return f"{mi}m {sec:02d}s"

    return s


def _safe_float(val: Optional[str], divisor: float = 1.0) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().lower()
    if not s or s in ("na", "n/a", "null", "none", "-"):
        return None
    try:
        num = float(s)
        return round(num / divisor, 2)
    except (ValueError, TypeError):
        return None


def _safe_int(val: Optional[str]) -> Optional[int]:
    if val is None:
        return None
    s = str(val).strip().lower()
    if not s or s in ("na", "n/a", "null", "none", "-"):
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


def _parse_pon_from_index(index: str) -> str:
    """
    Extract PON port label from SNMP table index.
    HiOSO HA7304 format: '<slot>.<pon>.<onu>' (e.g. '1.2.15' -> 'PON-2').
    """
    parts = index.split(".")
    if len(parts) >= 2:
        return f"PON-{parts[-2]}"
    return "PON-1"


def _index_sort_key(index: str) -> Tuple[int, ...]:
    parts = []
    for p in index.split("."):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    return tuple(parts)


async def poll_single_olt(olt: Dict[str, Any], full_ddm: bool = False) -> Dict[str, Any]:
    """Poll a single OLT gently (RAM bulkwalk + paced OAM DDM) and return its snapshot."""
    olt_id = olt["id"]
    lock = _get_olt_lock(olt_id)
    async with lock:
        return await _poll_single_olt_locked(olt, full_ddm=full_ddm)


async def _poll_single_olt_locked(olt: Dict[str, Any], full_ddm: bool = False) -> Dict[str, Any]:
    settings = get_settings()
    storage = get_storage()
    olt_id = olt["id"]
    snap_path = os.path.join(settings.DATA_DIR, "snapshots", f"{olt_id}.enc.json")
    prev_snap = storage.read_json(snap_path, default={}) or {}
    prev_onus_by_idx = {o["index"]: o for o in prev_snap.get("onus", [])}
    now_iso = datetime.now(timezone.utc).isoformat()

    poll_num = _olt_poll_counts.get(olt_id, 0)
    _olt_poll_counts[olt_id] = poll_num + 1
    should_poll_extra_ddm = (
        full_ddm
        or poll_num == 0
        or (DDM_EXTRA_EVERY_N_POLLS > 0 and poll_num % DDM_EXTRA_EVERY_N_POLLS == 0)
    )

    try:
        # 1. System Info (retry once after 2s to avoid false DOWN on brief embedded OLT spike)
        try:
            sys_res = await snmp_get(olt, list(SYSTEM_OIDS.values()))
        except SNMPError:
            await asyncio.sleep(2.0)
            sys_res = await snmp_get(olt, list(SYSTEM_OIDS.values()))

        raw_uptime = sys_res.get(SYSTEM_OIDS["sysUpTime"], "")
        sys_info = {
            "sys_descr": clean_snmp_str(sys_res.get(SYSTEM_OIDS["sysDescr"], "")),
            "uptime": format_uptime(raw_uptime),
            "uptime_raw": raw_uptime,
            "sys_name": clean_snmp_str(sys_res.get(SYSTEM_OIDS["sysName"], "")) or olt.get("name", ""),
        }

        # 2. Optional Health Info (only query non-empty OIDs)
        health_info: Dict[str, Any] = dict(prev_snap.get("health", {}) or {})
        active_health_oids = {k: v for k, v in OLT_HEALTH_OIDS.items() if v}
        if active_health_oids:
            try:
                health_res = await snmp_get(olt, list(active_health_oids.values()))
                for k, oid in active_health_oids.items():
                    val = _safe_float(health_res.get(oid))
                    if val is not None:
                        health_info[k] = val
            except SNMPError:
                pass

        # 3. PON Ports & Uplink Ports (fast bulkwalk with fallback; keep prev on transient error)
        pon_ports: List[Dict[str, Any]] = []
        uplink_ports: List[Dict[str, Any]] = []
        try:
            descrs = await snmp_walk(olt, PON_PORT_OIDS["port_descr"], use_bulk=True, max_repetitions=BULK_REPETITIONS)
            await asyncio.sleep(INTER_WALK_DELAY)
            statuses = await snmp_walk(olt, PON_PORT_OIDS["port_oper_status"], use_bulk=True, max_repetitions=BULK_REPETITIONS)
            for idx in sorted(descrs.keys(), key=_index_sort_key):
                descr = clean_snmp_str(descrs[idx])
                st_raw = str(statuses.get(idx, "")).strip().lower()
                port_status = "Up" if st_raw in ("1", "up") else "Down"
                low = descr.lower()
                if "pon" in low:
                    pon_ports.append({"index": idx, "name": descr, "status": port_status})
                elif any(k in low for k in ("g", "eth", "sfp", "xge", "ge", "up", "fe")):
                    uplink_ports.append({"index": idx, "name": descr, "status": port_status})
        except SNMPError:
            pon_ports = prev_snap.get("pon_ports", [])
            uplink_ports = prev_snap.get("uplink_ports", [])

        # 4. ONU Table Walks:
        #    - RAM tables (MAC, Status, Name, Distance) -> fast snmpbulkwalk (-Cr10)
        #    - Optical DDM (Rx every poll; Tx/Volt/Temp every N polls) -> gentle snmpwalk
        tables: Dict[str, Dict[str, str]] = {k: {} for k in ONU_TABLE_OIDS}
        walk_succeeded: Set[str] = set()
        primary_indices: Set[str] = set()

        for key, base_oid in ONU_TABLE_OIDS.items():
            if not base_oid:
                continue
            if key in DDM_EXTRA_KEYS and not should_poll_extra_ddm:
                continue

            use_bulk = key in FAST_BULK_KEYS
            try:
                await asyncio.sleep(INTER_WALK_DELAY)
                res = await snmp_walk(olt, base_oid, use_bulk=use_bulk, max_repetitions=BULK_REPETITIONS)
                if res:
                    tables[key] = res
                    walk_succeeded.add(key)
                    if key in ("onu_mac", "onu_status", "onu_name"):
                        primary_indices.update(res.keys())
            except SNMPError as exc:
                logger.warning("Walk '%s' (%s) failed on OLT %s: %s", key, base_oid, olt.get("name"), exc)

        # Fallback if primary tables missed an index present in distance/optical tables
        if not primary_indices:
            for res in tables.values():
                primary_indices.update(res.keys())
        # If ALL walks failed transiently but OLT responded to sysName, retain previous ONUs
        if not primary_indices and prev_onus_by_idx:
            primary_indices.update(prev_onus_by_idx.keys())

        onus: List[Dict[str, Any]] = []
        for idx in sorted(primary_indices, key=_index_sort_key):
            prev_o = prev_onus_by_idx.get(idx, {})

            raw_status = str(tables["onu_status"].get(idx, "")).strip().lower()
            if raw_status:
                status_label = ONU_STATUS_MAP.get(raw_status, raw_status.title())
            else:
                status_label = prev_o.get("status", "Unknown")

            raw_mac = tables["onu_mac"].get(idx, "")
            mac_val = format_mac(raw_mac) if raw_mac else prev_o.get("mac", "")

            raw_name = clean_snmp_str(tables["onu_name"].get(idx, ""))
            if raw_name:
                name_val = raw_name
            elif "onu_name" in walk_succeeded:
                name_val = f"ONU-{idx}"
            else:
                name_val = prev_o.get("name") or f"ONU-{idx}"

            dist_val = _safe_int(tables["onu_distance"].get(idx))
            if dist_val is None and "onu_distance" not in walk_succeeded:
                dist_val = prev_o.get("distance")

            rx_power = _safe_float(tables["onu_rx_power"].get(idx), OPTICAL_SCALE["rx_power_divisor"])
            if rx_power is None and "onu_rx_power" not in walk_succeeded:
                rx_power = prev_o.get("rx_power")

            tx_power = _safe_float(tables["onu_tx_power"].get(idx), OPTICAL_SCALE["tx_power_divisor"])
            if tx_power is None and "onu_tx_power" not in walk_succeeded:
                tx_power = prev_o.get("tx_power")

            temp_val = _safe_float(tables["onu_temperature"].get(idx), OPTICAL_SCALE["temperature_divisor"])
            if temp_val is None and "onu_temperature" not in walk_succeeded:
                temp_val = prev_o.get("temperature")

            volt_val = _safe_float(tables["onu_voltage"].get(idx), OPTICAL_SCALE["voltage_divisor"])
            if volt_val is None and "onu_voltage" not in walk_succeeded:
                volt_val = prev_o.get("voltage")

            prev_status = prev_o.get("status")
            mib_down_time = tables["onu_last_down_time"].get(idx, "")
            mib_down_cause = tables["onu_last_down_cause"].get(idx, "")

            last_down_time = mib_down_time or prev_o.get("last_down_time", "")
            last_down_cause = mib_down_cause or prev_o.get("last_down_cause", "")

            # Track disconnect timestamp directly in Omina (HiOSO MIB doesn't expose last_down_time)
            if status_label != "Online" and status_label != "Unknown":
                if prev_status == "Online":
                    last_down_time = now_iso
                    last_down_cause = f"Disconnect ({status_label})"
                elif not last_down_time:
                    last_down_time = now_iso
                    last_down_cause = f"Terdeteksi {status_label}"

            onus.append({
                "index": idx,
                "pon_port": _parse_pon_from_index(idx),
                "mac": mac_val,
                "name": name_val,
                "status": status_label,
                "rx_power": rx_power,
                "tx_power": tx_power,
                "temperature": temp_val,
                "voltage": volt_val,
                "distance": dist_val,
                "last_down_time": last_down_time,
                "last_down_cause": last_down_cause,
            })

        # 5. Detect status changes for ring buffer history
        history: List[Dict[str, Any]] = prev_snap.get("history", [])
        for onu in onus:
            old_st = prev_onus_by_idx.get(onu["index"], {}).get("status")
            if old_st and old_st != onu["status"]:
                history.append({
                    "timestamp": now_iso,
                    "onu_index": onu["index"],
                    "onu_name": onu["name"],
                    "mac": onu["mac"],
                    "from_status": old_st,
                    "to_status": onu["status"],
                })
        history = history[-settings.HISTORY_RING_SIZE:]

        snapshot = {
            "olt_id": olt_id,
            "status": "up",
            "error": None,
            "last_polled": now_iso,
            "system": sys_info,
            "health": health_info,
            "pon_ports": pon_ports,
            "uplink_ports": uplink_ports,
            "onus": onus,
            "history": history,
        }
        storage.write_json(snap_path, snapshot)
        return snapshot

    except Exception as exc:
        logger.warning("Polling failed for OLT %s (%s): %s", olt.get("name"), olt.get("host"), exc)
        snapshot = {
            "olt_id": olt_id,
            "status": "down",
            "error": str(exc),
            "last_polled": now_iso,
            "system": prev_snap.get("system", {}),
            "health": prev_snap.get("health", {}),
            "pon_ports": prev_snap.get("pon_ports", []),
            "uplink_ports": prev_snap.get("uplink_ports", []),
            "onus": prev_snap.get("onus", []),
            "history": prev_snap.get("history", []),
        }
        storage.write_json(snap_path, snapshot)
        return snapshot


class PollerWorker:
    """Background asyncio worker that polls all active OLTs concurrently without overlapping per OLT."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._last_poll_ts: Dict[str, float] = {}
        self._in_progress: Set[str] = set()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop())
            logger.info("SNMP PollerWorker started.")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("SNMP PollerWorker stopped.")

    async def _run_loop(self) -> None:
        settings = get_settings()
        storage = get_storage()
        sem = asyncio.Semaphore(settings.MAX_CONCURRENT_POLLS)

        async def _bounded_poll(olt: Dict[str, Any]) -> None:
            olt_id = olt["id"]
            self._in_progress.add(olt_id)
            try:
                async with sem:
                    await poll_single_olt(olt)
            finally:
                self._last_poll_ts[olt_id] = time.monotonic()
                self._in_progress.discard(olt_id)

        while not self._stop_event.is_set():
            try:
                olts_path = os.path.join(settings.DATA_DIR, "olts.enc.json")
                cfg_path = os.path.join(settings.DATA_DIR, "app_settings.enc.json")
                olts: List[Dict[str, Any]] = storage.read_json(olts_path, default=[]) or []
                app_cfg: Dict[str, Any] = storage.read_json(cfg_path, default={}) or {}
                global_interval = max(int(app_cfg.get("global_poll_interval") or settings.DEFAULT_POLL_INTERVAL or 180), 15)
                use_global = bool(app_cfg.get("use_global_poll_interval", True))
                now = time.monotonic()

                for olt in olts:
                    olt_id = olt["id"]
                    if not olt.get("active", True) or olt_id in self._in_progress:
                        continue
                    olt_interval = int(olt.get("poll_interval") or 0)
                    interval = global_interval if (use_global or olt_interval <= 0) else olt_interval
                    last_ts = self._last_poll_ts.get(olt_id, 0.0)
                    if now - last_ts >= interval:
                        self._last_poll_ts[olt_id] = now
                        asyncio.create_task(_bounded_poll(olt))

            except Exception as exc:
                logger.error("Error in PollerWorker loop: %s", exc)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

    async def force_sync_all(self, olts: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Immediately poll all active OLTs concurrently (with per-OLT lock) and reset timers."""
        settings = get_settings()
        sem = asyncio.Semaphore(settings.MAX_CONCURRENT_POLLS)
        active_olts = [o for o in olts if o.get("active", True)]

        async def _run_one(olt: Dict[str, Any]) -> Dict[str, Any]:
            olt_id = olt["id"]
            self._in_progress.add(olt_id)
            try:
                async with sem:
                    return await poll_single_olt(olt, full_ddm=True)
            finally:
                self._last_poll_ts[olt_id] = time.monotonic()
                self._in_progress.discard(olt_id)

        snaps = await asyncio.gather(*[_run_one(o) for o in active_olts], return_exceptions=True)
        up = sum(1 for s in snaps if isinstance(s, dict) and s.get("status") == "up")
        down = len(active_olts) - up
        return {"synced": len(active_olts), "up": up, "down": down}


poller_worker = PollerWorker()
