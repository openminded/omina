#!/usr/bin/env python3
"""
CLI Helper untuk testing snmpwalk / snmpget ke satu OLT HiOSO.
Contoh penggunaan:
  python scripts/test_snmp.py --host 192.168.0.88 --version 2c --community SNMPREAD --oid 1.3.6.1.2.1.1
  python scripts/test_snmp.py --host 192.168.0.88 --version 3 --user v3read --auth-proto MD5 --auth-pass v3read2017 --priv-proto DES --priv-pass v3read2017 --oid 1.3.6.1.4.1.17409
"""
import argparse
import asyncio
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.poller.snmp_client import snmp_get, snmp_walk, SNMPError


async def main() -> None:
    parser = argparse.ArgumentParser(description="HiOSO OLT SNMP Walk/Get Test CLI")
    parser.add_argument("--host", required=True, help="IP/Host OLT")
    parser.add_argument("--port", type=int, default=161, help="SNMP Port (default: 161)")
    parser.add_argument("--version", default="2c", choices=["2c", "3"], help="SNMP Version")
    parser.add_argument("--community", default="public", help="SNMPv2c Read Community")
    parser.add_argument("--user", default="", help="SNMPv3 Username")
    parser.add_argument("--level", default="authPriv", choices=["noAuthNoPriv", "authNoPriv", "authPriv"])
    parser.add_argument("--auth-proto", default="MD5", choices=["MD5", "SHA"])
    parser.add_argument("--auth-pass", default="", help="SNMPv3 Auth Password")
    parser.add_argument("--priv-proto", default="DES", choices=["DES", "AES"])
    parser.add_argument("--priv-pass", default="", help="SNMPv3 Priv Password")
    parser.add_argument("--oid", default="1.3.6.1.2.1.1", help="Base OID to walk or get")
    parser.add_argument("--get", action="store_true", help="Use snmpget instead of snmpwalk")

    args = parser.parse_args()
    olt = {
        "host": args.host,
        "port": args.port,
        "snmp_version": args.version,
        "community": args.community,
        "v3_username": args.user,
        "v3_security_level": args.level,
        "v3_auth_protocol": args.auth_proto,
        "v3_auth_password": args.auth_pass,
        "v3_priv_protocol": args.priv_proto,
        "v3_priv_password": args.priv_pass,
        "timeout": 5,
    }

    try:
        if args.get:
            res = await snmp_get(olt, [args.oid])
        else:
            res = await snmp_walk(olt, args.oid)
        print(f"Success! Found {len(res)} entries:")
        for k, v in res.items():
            print(f"  {k} = {v}")
    except SNMPError as exc:
        print(f"SNMP Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
