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

# PON Port Table OIDs (Standard IF-MIB -> Pon-Nni1..Pon-Nni4)
PON_PORT_OIDS = {
    "port_descr": "1.3.6.1.2.1.2.2.1.2",        # ifDescr
    "port_oper_status": "1.3.6.1.2.1.2.2.1.8",  # ifOperStatus (1=up, 2=down)
}

# ONU Table OIDs - HiOSO Enterprise 1.3.6.1.4.1.25355
# - ucCfgONUTable:        1.3.6.1.4.1.25355.3.2.6.3.2.1.<col>.<slot>.<pon>.<onu>
# - ucOpticModuleOnuTable: 1.3.6.1.4.1.25355.3.2.6.14.2.1.<col>.<slot>.<pon>.<onu>
# Kosongkan "" untuk field yang tidak didukung oleh firmware OLT.
ONU_TABLE_OIDS = {
    "onu_mac": "1.3.6.1.4.1.25355.3.2.6.3.2.1.11",         # ucCfgONUPhysicalID (MAC Address)
    "onu_status": "1.3.6.1.4.1.25355.3.2.6.3.2.1.39",      # ucCfgONULinkStatus (1=Online, 2=Offline)
    "onu_name": "1.3.6.1.4.1.25355.3.2.6.3.2.1.37",        # ucCfgONUName (Nama Pelanggan)
    "onu_distance": "1.3.6.1.4.1.25355.3.2.6.3.2.1.25",    # ucCfgONURTT (Jarak / RTT)
    "onu_rx_power": "1.3.6.1.4.1.25355.3.2.6.14.2.1.8",    # Optical Rx Power (STRING dBm, misal "-20.36")
    "onu_tx_power": "1.3.6.1.4.1.25355.3.2.6.14.2.1.4",    # Optical Tx Power (STRING dBm, misal "2.05")
    "onu_voltage": "1.3.6.1.4.1.25355.3.2.6.14.2.1.5",     # Optical Voltage / Vcc (STRING V, misal "3.25")
    "onu_temperature": "1.3.6.1.4.1.25355.3.2.6.14.2.1.7", # Optical Temperature (STRING C)
    "onu_last_down_time": "",                              # Tidak tersedia di MIB HA7304
    "onu_last_down_cause": "",                             # Tidak tersedia di MIB HA7304
}

# HiOSO HA7304 mengembalikan nilai optik sudah dalam format desimal string (misal "-4.20", "2.05", "3.25"),
# sehingga divisor = 1.0. Ubah ke 10.0 / 100.0 jika Anda punya OLT seri lain yang mengembalikan integer berskala.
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

# Gunakan snmpwalk standar (False) agar CPU embedded OLT HiOSO HA7304 lebih stabil
# dan tidak timeout saat membaca tabel OAM/DDM optik.
USE_BULKWALK = False
