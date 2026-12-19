import asyncio
import logging
import re
import shutil
from typing import Any, Dict, List, Optional, Tuple

from app.config import get_settings

logger = logging.getLogger("omina.snmp")


class SNMPError(Exception):
    """Raised when an SNMP command fails or times out."""


def _build_snmp_args(
    host: str,
    port: int,
    version: str,
    community: str = "public",
    v3_username: str = "",
    v3_security_level: str = "authPriv",
    v3_auth_protocol: str = "MD5",
    v3_auth_password: str = "",
    v3_priv_protocol: str = "DES",
    v3_priv_password: str = "",
    timeout: int = 5,
    retries: int = 2,
) -> List[str]:
    args = [
        "-On",        # Numeric OIDs for reliable parsing
        "-Oq",        # Quick print (OID value)
        "-m", "",     # Skip loading text MIBs for fast numeric polling
        "-t", str(timeout),
        "-r", str(retries),
    ]

    ver = version.lower().strip()
    if ver in ("2c", "v2c", "2"):
        args.extend(["-v", "2c", "-c", community])
    elif ver in ("1", "v1"):
        args.extend(["-v", "1", "-c", community])
    elif ver in ("3", "v3"):
        args.extend(["-v", "3", "-u", v3_username, "-l", v3_security_level])
        if v3_security_level in ("authNoPriv", "authPriv"):
            args.extend(["-a", v3_auth_protocol.upper(), "-A", v3_auth_password])
        if v3_security_level == "authPriv":
            args.extend(["-x", v3_priv_protocol.upper(), "-X", v3_priv_password])
    else:
        raise SNMPError(f"Unsupported SNMP version: {version}")

    args.append(f"{host}:{port}")
    return args


def _parse_snmp_line(line: str) -> Optional[Tuple[str, str]]:
    line = line.strip()
    if (
        not line
        or "No Such Object" in line
        or "No Such Instance" in line
        or "No more variables" in line
        or line.startswith("End of MIB")
    ):
        return None
    parts = line.split(None, 1)
    if len(parts) == 1:
        return parts[0], ""
    oid, val = parts[0], parts[1].strip()
    if val.startswith('"') and val.endswith('"') and len(val) >= 2:
        val = val[1:-1]
    return oid, val


async def _run_snmp_cmd(
    cmd: str,
    args: List[str],
    proc_timeout: int,
    allow_partial: bool = False,
) -> str:
    if not shutil.which(cmd):
        raise SNMPError(
            f"'{cmd}' binary not found. Install net-snmp (apt install snmp) on Ubuntu/Docker."
        )
    proc = await asyncio.create_subprocess_exec(
        cmd,
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=proc_timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise SNMPError(f"SNMP command timed out after {proc_timeout}s")

    out_str = stdout.decode("utf-8", errors="replace")
    err_str = stderr.decode("utf-8", errors="replace").strip()

    if proc.returncode != 0:
        if allow_partial and out_str.strip():
            logger.warning("%s returned partial data (code %s): %s", cmd, proc.returncode, err_str)
            return out_str
        raise SNMPError(err_str or f"{cmd} exited with code {proc.returncode}")
    return out_str


async def snmp_get(olt: Dict[str, Any], oids: List[str], retries_override: Optional[int] = None) -> Dict[str, str]:
    valid_oids = [o for o in oids if o]
    if not valid_oids:
        return {}
    settings = get_settings()
    timeout = int(olt.get("timeout", settings.SNMP_TIMEOUT))
    retries = retries_override if retries_override is not None else max(int(settings.SNMP_RETRIES), 2)
    base_args = _build_snmp_args(
        host=olt["host"],
        port=int(olt.get("port", 161)),
        version=olt.get("snmp_version", "2c"),
        community=olt.get("community", "public"),
        v3_username=olt.get("v3_username", ""),
        v3_security_level=olt.get("v3_security_level", "authPriv"),
        v3_auth_protocol=olt.get("v3_auth_protocol", "MD5"),
        v3_auth_password=olt.get("v3_auth_password", ""),
        v3_priv_protocol=olt.get("v3_priv_protocol", "DES"),
        v3_priv_password=olt.get("v3_priv_password", ""),
        timeout=timeout,
        retries=retries,
    )
    proc_timeout = timeout * (retries + 1) + 5
    output = await _run_snmp_cmd("snmpget", base_args + valid_oids, proc_timeout=proc_timeout)
    result: Dict[str, str] = {}
    for line in output.splitlines():
        parsed = _parse_snmp_line(line)
        if parsed:
            oid, val = parsed
            result[oid.lstrip(".")] = val
    return result


async def snmp_walk(
    olt: Dict[str, Any],
    base_oid: str,
    use_bulk: bool = False,
    max_repetitions: int = 10,
) -> Dict[str, str]:
    if not base_oid:
        return {}
    settings = get_settings()
    timeout = int(olt.get("timeout", settings.SNMP_TIMEOUT))
    retries = max(int(settings.SNMP_RETRIES), 2)
    ver = olt.get("snmp_version", "2c").lower().strip()
    can_bulk = use_bulk and ver in ("2c", "v2c", "2", "3", "v3")
    cmd = "snmpbulkwalk" if can_bulk else "snmpwalk"

    def _make_args(is_bulk: bool) -> List[str]:
        args = _build_snmp_args(
            host=olt["host"],
            port=int(olt.get("port", 161)),
            version=ver,
            community=olt.get("community", "public"),
            v3_username=olt.get("v3_username", ""),
            v3_security_level=olt.get("v3_security_level", "authPriv"),
            v3_auth_protocol=olt.get("v3_auth_protocol", "MD5"),
            v3_auth_password=olt.get("v3_auth_password", ""),
            v3_priv_protocol=olt.get("v3_priv_protocol", "DES"),
            v3_priv_password=olt.get("v3_priv_password", ""),
            timeout=timeout,
            retries=retries,
        )
        if is_bulk:
            args = [f"-Cr{max_repetitions}"] + args
        return args

    proc_timeout = max(timeout * (retries + 1) + 20, 120)
    try:
        output = await _run_snmp_cmd(
            cmd,
            _make_args(can_bulk) + [base_oid],
            proc_timeout=proc_timeout,
            allow_partial=True,
        )
    except SNMPError:
        if can_bulk:
            # Automatic fallback to gentle snmpwalk if OLT rejects/times out on bulkwalk
            logger.info("Bulkwalk failed on %s (%s); falling back to snmpwalk", olt.get("host"), base_oid)
            output = await _run_snmp_cmd(
                "snmpwalk",
                _make_args(False) + [base_oid],
                proc_timeout=proc_timeout,
                allow_partial=True,
            )
        else:
            raise

    result: Dict[str, str] = {}
    prefix = base_oid.lstrip(".") + "."
    for line in output.splitlines():
        parsed = _parse_snmp_line(line)
        if parsed:
            oid, val = parsed
            clean_oid = oid.lstrip(".")
            index = clean_oid[len(prefix):] if clean_oid.startswith(prefix) else clean_oid
            result[index] = val
    return result


def format_mac(raw: str) -> str:
    """Normalize MAC address from hex string or space-separated bytes to AA:BB:CC:DD:EE:FF."""
    cleaned = re.sub(r"[^0-9a-fA-F]", "", raw)
    if len(cleaned) == 12:
        return ":".join(cleaned[i:i + 2].upper() for i in range(0, 12, 2))
    return raw.strip()
