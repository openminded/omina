"""
HiOSO EPON OLT (HA7304 / HA7302 Series) OID Mapping Configuration
=================================================================
Diverifikasi langsung dari MIB resmi `HAISHUO-NMS-MIB_.rmp` dan
live SNMP query pada HiOSO HA7304 (Enterprise OID: 1.3.6.1.4.1.25355).

Index tabel ONU pada HiOSO HA7304 berbentuk: `.{slot}.{pon}.{onu}`
Contoh: `.1.1.1` = Slot 1, PON 1, ONU 1
"""

# Standard MIB-2 OIDs (Universal)
SYSTEM_OIDS = {
    "sysDescr": "1.3.6.1.2.1.1.1.0",
    "sysUpTime": "1.3.6.1.2.1.1.3.0",
    "sysName": "1.3.6.1.2.1.1.5.0",
}

# System Health OIDs (Kosongkan "" jika model OLT tidak mendukung OID tersebut)
OLT_HEALTH_OIDS = {
    "cpu_usage": "",
    "memory_usage": "",
    "temperature": "1.3.6.1.4.1.25355.3.1.8.1.1.4.1",  # ucChsTmp (Chassis Temp)
}

# PON Port & Uplink Table OIDs (Standard IF-MIB -> Pon-Nni1..4, G1..4)
PON_PORT_OIDS = {
    "port_descr": "1.3.6.1.2.1.2.2.1.2",        # ifDescr
    "port_oper_status": "1.3.6.1.2.1.2.2.1.8",  # ifOperStatus (1=up, 2=down)
}

# ONU Table OIDs - HiOSO Enterprise 1.3.6.1.4.1.25355
# - ucCfgONUTable:         1.3.6.1.4.1.25355.3.2.6.3.2.1.<col>.<slot>.<pon>.<onu> (RAM OLT - cepat)
# - ucOpticModuleOnuTable: 1.3.6.1.4.1.25355.3.2.6.14.2.1.<col>.<slot>.<pon>.<onu> (OAM DDM - lambat)
ONU_TABLE_OIDS = {
    "onu_mac": "1.3.6.1.4.1.25355.3.2.6.3.2.1.11",         # ucCfgONUPhysicalID (MAC Address)
    "onu_status": "1.3.6.1.4.1.25355.3.2.6.3.2.1.39",      # ucCfgONULinkStatus (1=Online, 2=Offline)
    "onu_name": "1.3.6.1.4.1.25355.3.2.6.3.2.1.37",        # ucCfgONUName (Nama Pelanggan)
    "onu_distance": "1.3.6.1.4.1.25355.3.2.6.3.2.1.25",    # ucCfgONURTT (Jarak / RTT)
    "onu_rx_power": "1.3.6.1.4.1.25355.3.2.6.14.2.1.8",    # Optical Rx Power (STRING dBm)
    "onu_tx_power": "1.3.6.1.4.1.25355.3.2.6.14.2.1.4",    # Optical Tx Power (STRING dBm)
    "onu_voltage": "1.3.6.1.4.1.25355.3.2.6.14.2.1.5",     # Optical Voltage / Vcc (STRING V)
    "onu_temperature": "1.3.6.1.4.1.25355.3.2.6.14.2.1.7", # Optical Temperature (STRING C)
    "onu_last_down_time": "",
    "onu_last_down_cause": "",
}

# HiOSO HA7304 mengembalikan nilai optik sudah dalam format desimal string (misal "-4.20", "2.05", "3.25")
OPTICAL_SCALE = {
    "rx_power_divisor": 1.0,
    "tx_power_divisor": 1.0,
    "temperature_divisor": 1.0,
    "voltage_divisor": 1.0,
}

# Mapping kode status ONU dari MIB ke label standar
ONU_STATUS_MAP = {
    "1": "Online",
    "up": "Online",
    "online": "Online",
    "2": "Offline",
    "down": "Offline",
    "offline": "Offline",
    "3": "LOS",
    "los": "LOS",
    "4": "Dying Gasp",
    "dyinggasp": "Dying Gasp",
}

# Optimasi performa untuk CPU embedded OLT (HiOSO HA7304 / HA7302):
# - Tabel RAM (MAC, Status, Name, Distance) aman & 10x lebih cepat pakai snmpbulkwalk (-Cr10).
# - Tabel OAM DDM (Rx, Tx, Volt, Temp) dibaca pelan lewat snmpwalk agar snmpd OLT tidak hang/timeout.
FAST_BULK_KEYS = {"onu_mac", "onu_status", "onu_name", "onu_distance"}
DDM_EXTRA_KEYS = {"onu_tx_power", "onu_voltage", "onu_temperature"}

# Polling Tx Power / Voltage / Temp setiap N siklus (Rx Power tetap setiap siklus).
# Mengurangi beban OAM DDM ke CPU OLT hingga 75% sehingga hampir tidak pernah timeout!
DDM_EXTRA_EVERY_N_POLLS = 5

# Jeda singkat antar walk tabel pada 1 OLT (detik) agar CPU OLT sempat memproses trafik normal
INTER_WALK_DELAY = 0.25
BULK_REPETITIONS = 10
