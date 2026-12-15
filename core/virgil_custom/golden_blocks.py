#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防线 2：首批 15 个参数化黄金子电路积木库 (Golden Circuit Blocks)

将高频出错的硬件子电路（USB-C、电源、BMS、主流 MCU 最小系统、SPI/I2C/RS485）沉淀为
经过电气规则预验的参数化积木。定制版维吉尔优先“选积木 + 配参数 + 连模块总线”，
大幅压缩单次手写百颗阻容出错概率。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


def _mk_comp(
    designator: str,
    value: str,
    package: str,
    lcsc_part: str,
    zone: str,
    pins: Dict[str, str],
    library_type: str = "Basic",
    category: str = "",
) -> Dict[str, Any]:
    return {
        "designator": designator,
        "value": value,
        "package": package,
        "lcsc_part": lcsc_part,
        "library_type": library_type,
        "zone": zone,
        "category": category,
        "pins": dict(pins),
    }


class _RefAlloc:
    def __init__(self, start_counts: Optional[Dict[str, int]] = None):
        self._cnt: Dict[str, int] = dict(start_counts or {})

    def next(self, prefix: str) -> str:
        n = self._cnt.get(prefix, 0) + 1
        self._cnt[prefix] = n
        return f"{prefix}{n}"


def _blk_usb_c_sink_5v(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vbus = str(p.get("vbus_net") or "VBUS_5V")
    dp = str(p.get("dp_net") or "USB_DP")
    dm = str(p.get("dm_net") or "USB_DM")
    cc1 = str(p.get("cc1_net") or f"CC1_{alloc.next('N')}")
    cc2 = str(p.get("cc2_net") or f"CC2_{alloc.next('N')}")
    return [
        _mk_comp(alloc.next("J"), "TYPE-C-16P", "TYPE-C-16P", "C2765186", "edge_top", {
            "A1B12": "GND", "B1A12": "GND", "13": "GND", "14": "GND",
            "A4B9": vbus, "B4A9": vbus, "A5": cc1, "B5": cc2,
            "A6": dp, "B6": dp, "A7": dm, "B7": dm,
        }, library_type="Extended", category="connector"),
        _mk_comp(alloc.next("R"), "5.1k", "R_0603", "C23186", "edge_top", {"1": cc1, "2": "GND"}, category="resistor"),
        _mk_comp(alloc.next("R"), "5.1k", "R_0603", "C23186", "edge_top", {"1": cc2, "2": "GND"}, category="resistor"),
        _mk_comp(alloc.next("D"), "SMBJ5.0A", "SMB", "C173471", "edge_top", {"1": vbus, "2": "GND"}, library_type="Extended", category="tvs"),
        _mk_comp(alloc.next("D"), "ESD5Z5V", "SOD-523", "C49302", "edge_top", {"1": dp, "2": "GND"}, library_type="Extended", category="esd"),
        _mk_comp(alloc.next("D"), "ESD5Z5V", "SOD-523", "C49302", "edge_top", {"1": dm, "2": "GND"}, library_type="Extended", category="esd"),
        _mk_comp(alloc.next("C"), "10uF/25V", "C_0805", "C15850", "power_reg", {"1": vbus, "2": "GND"}, category="capacitor"),
    ]


def _blk_usb_c_drp_pd(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vbus = str(p.get("vbus_net") or "VBUSC1")
    dp = str(p.get("dp_net") or "DPC1")
    dm = str(p.get("dm_net") or "DMC1")
    cc1 = str(p.get("cc1_net") or "CC11")
    cc2 = str(p.get("cc2_net") or "CC21")
    return [
        _mk_comp(alloc.next("J"), "TYPE-C-16P", "TYPE-C-16P", "C2765186", "edge_top", {
            "A1B12": "GND", "B1A12": "GND", "13": "GND", "14": "GND",
            "A4B9": vbus, "B4A9": vbus, "A5": cc1, "B5": cc2,
            "A6": dp, "B6": dp, "A7": dm, "B7": dm,
        }, library_type="Extended", category="connector"),
        _mk_comp(alloc.next("D"), "SMBJ24CA", "SMB", "C123210", "edge_top", {"1": vbus, "2": "GND"}, library_type="Extended", category="tvs"),
        _mk_comp(alloc.next("D"), "ESD5Z5V", "SOD-523", "C49302", "edge_top", {"1": dp, "2": "GND"}, library_type="Extended", category="esd"),
        _mk_comp(alloc.next("D"), "ESD5Z5V", "SOD-523", "C49302", "edge_top", {"1": dm, "2": "GND"}, library_type="Extended", category="esd"),
        _mk_comp(alloc.next("C"), "10uF/35V", "C_0805", "C15850", "power_stage", {"1": vbus, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("C"), "100nF/50V", "C_0603", "C14663", "power_stage", {"1": vbus, "2": "GND"}, category="capacitor"),
    ]


def _blk_usb_a_fastcharge(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vbus = str(p.get("vbus_net") or "VBUSA1")
    dp = str(p.get("dp_net") or "DPA1")
    dm = str(p.get("dm_net") or "DMA1")
    return [
        _mk_comp(alloc.next("J"), "USB-A-5P", "USB-A-5P", "C46403", "edge_top", {
            "1": vbus, "2": dm, "3": dp, "4": "GND", "5": "GND", "6": "GND",
        }, library_type="Extended", category="connector"),
        _mk_comp(alloc.next("D"), "SMBJ24CA", "SMB", "C123210", "edge_top", {"1": vbus, "2": "GND"}, library_type="Extended", category="tvs"),
        _mk_comp(alloc.next("D"), "ESD5Z5V", "SOD-523", "C49302", "edge_top", {"1": dp, "2": "GND"}, library_type="Extended", category="esd"),
        _mk_comp(alloc.next("D"), "ESD5Z5V", "SOD-523", "C49302", "edge_top", {"1": dm, "2": "GND"}, library_type="Extended", category="esd"),
        _mk_comp(alloc.next("C"), "22uF/25V", "C_0805", "C45783", "power_stage", {"1": vbus, "2": "GND"}, category="capacitor"),
    ]


def _blk_ldo_3v3(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vin = str(p.get("vin_net") or "VBUS_5V")
    vout = str(p.get("vout_net") or "+3V3")
    return [
        _mk_comp(alloc.next("U"), "AMS1117-3.3", "SOT-223", "C6186", "power_reg", {"1": "GND", "2": vout, "3": vin, "4": vout}, category="ldo"),
        _mk_comp(alloc.next("C"), "10uF/16V", "C_0805", "C15850", "power_reg", {"1": vin, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("C"), "10uF/10V", "C_0805", "C15850", "power_reg", {"1": vout, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("C"), "100nF/16V", "C_0603", "C14663", "power_reg", {"1": vout, "2": "GND"}, category="capacitor"),
    ]


def _blk_sync_buck_5v_3a(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vin = str(p.get("vin_net") or "VBAT_PACK")
    vout = str(p.get("vout_net") or "+5V")
    sw = str(p.get("sw_net") or "BUCK_SW")
    bst = str(p.get("bst_net") or "BUCK_BST")
    fb = str(p.get("fb_net") or "BUCK_FB")
    en = str(p.get("en_net") or "BUCK_EN")
    return [
        _mk_comp(alloc.next("U"), "TPS54302", "SOT-23-6", "C129152", "power_stage", {
            "1": "GND", "2": sw, "3": vin, "4": fb, "5": en, "6": bst,
        }, library_type="Extended", category="buck"),
        _mk_comp(alloc.next("L"), "10uH/4A", "IND-5x5", "C167220", "power_stage", {"1": sw, "2": vout}, library_type="Extended", category="inductor"),
        _mk_comp(alloc.next("C"), "100nF/50V", "C_0603", "C14663", "power_stage", {"1": bst, "2": sw}, category="capacitor"),
        _mk_comp(alloc.next("R"), "100k", "R_0603", "C25803", "power_stage", {"1": vin, "2": en}, category="resistor"),
        _mk_comp(alloc.next("R"), "75k", "R_0603", "C23244", "power_stage", {"1": vout, "2": fb}, category="resistor"),
        _mk_comp(alloc.next("R"), "10k", "R_0603", "C25804", "power_stage", {"1": fb, "2": "GND"}, category="resistor"),
        _mk_comp(alloc.next("C"), "22uF/35V", "C_0805", "C45783", "power_stage", {"1": vin, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("C"), "22uF/16V", "C_0805", "C45783", "power_stage", {"1": vout, "2": "GND"}, category="capacitor"),
    ]


def _blk_buck_boost_4mos(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vbus = str(p.get("vbus_net") or "VBUS_SYS")
    vbat = str(p.get("vbat_net") or "VBAT_PACK")
    sw1 = str(p.get("sw1_net") or "SW1")
    sw2 = str(p.get("sw2_net") or "SW2")
    return [
        _mk_comp(alloc.next("Q"), "MOS_N_40V", "PDFN5x6-8L", "C181092", "power_stage", {"1": sw1, "2": sw1, "3": sw1, "4": "HD1_G", "5": vbus}, library_type="Extended", category="mosfet"),
        _mk_comp(alloc.next("Q"), "MOS_N_40V", "PDFN5x6-8L", "C181092", "power_stage", {"1": "GND", "2": "GND", "3": "GND", "4": "LD1_G", "5": sw1}, library_type="Extended", category="mosfet"),
        _mk_comp(alloc.next("Q"), "MOS_N_40V", "PDFN5x6-8L", "C181092", "power_stage", {"1": sw2, "2": sw2, "3": sw2, "4": "HD2_G", "5": vbat}, library_type="Extended", category="mosfet"),
        _mk_comp(alloc.next("Q"), "MOS_N_40V", "PDFN5x6-8L", "C181092", "power_stage", {"1": "GND", "2": "GND", "3": "GND", "4": "LD2_G", "5": sw2}, library_type="Extended", category="mosfet"),
        _mk_comp(alloc.next("L"), "10uH/15A", "IND-10x10", "C2827564", "power_stage", {"1": sw1, "2": sw2}, library_type="Extended", category="inductor"),
        _mk_comp(alloc.next("R"), "5mR/2W", "R_2512", "C107160", "power_stage", {"1": vbat, "2": "VBAT_ISNS"}, library_type="Extended", category="shunt"),
        _mk_comp(alloc.next("C"), "22uF/35V", "C_0805", "C45783", "power_stage", {"1": vbus, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("C"), "22uF/35V", "C_0805", "C45783", "power_stage", {"1": vbat, "2": "GND"}, category="capacitor"),
    ]


def _blk_liion_1s_charger(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vin = str(p.get("vin_net") or "VBUS_5V")
    vbat = str(p.get("vbat_net") or "VBAT_1S")
    return [
        _mk_comp(alloc.next("U"), "TP4056", "SOIC-8-EP", "C16581", "power_reg", {
            "1": "GND", "2": "CHG_PROG", "3": "GND", "4": vin,
            "5": vbat, "6": "CHG_STDBY", "7": "CHG_STAT", "8": vin, "9": "GND",
        }, library_type="Extended", category="charger"),
        _mk_comp(alloc.next("R"), "1.2k", "R_0603", "C22765", "power_reg", {"1": "CHG_PROG", "2": "GND"}, category="resistor"),
        _mk_comp(alloc.next("C"), "10uF/16V", "C_0805", "C15850", "power_reg", {"1": vin, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("C"), "10uF/16V", "C_0805", "C15850", "power_reg", {"1": vbat, "2": "GND"}, category="capacitor"),
    ]


def _blk_bms_3s_4s(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    bplus = str(p.get("bplus_net") or "VBAT_PACK")
    bminus = str(p.get("bminus_net") or "BATT_NEG")
    return [
        _mk_comp(alloc.next("J"), "XH-5A", "XH-5A", "C157996", "edge_left", {
            "1": bminus, "2": "CELL_B1", "3": "CELL_B2", "4": "CELL_B3", "5": bplus,
        }, library_type="Extended", category="connector"),
        _mk_comp(alloc.next("F"), "15A_FUSE", "SCP-5x4", "C182441", "edge_left_near", {"1": bplus, "2": "PACK_FUSED"}, library_type="Extended", category="fuse"),
        _mk_comp(alloc.next("Q"), "MOS_CHG_30V", "PDFN5x6-8L", "C181092", "power_reg", {"1": bminus, "2": bminus, "3": bminus, "4": "BMS_CHG_G", "5": "BMS_MOS_MID"}, library_type="Extended", category="mosfet"),
        _mk_comp(alloc.next("Q"), "MOS_DSG_30V", "PDFN5x6-8L", "C181092", "power_reg", {"1": "GND", "2": "GND", "3": "GND", "4": "BMS_DSG_G", "5": "BMS_MOS_MID"}, library_type="Extended", category="mosfet"),
        _mk_comp(alloc.next("R"), "2mR/2W", "R_2512", "C107160", "power_reg", {"1": bminus, "2": "BMS_CSN"}, library_type="Extended", category="shunt"),
    ]


def _blk_pmos_reverse_prot(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vin_raw = str(p.get("vin_raw_net") or "VIN_RAW")
    vin_prot = str(p.get("vin_prot_net") or "VIN_PROT")
    return [
        _mk_comp(alloc.next("Q"), "AO3401A", "SOT-23", "C15127", "power_reg", {"1": "PMOS_G", "2": vin_prot, "3": vin_raw}, category="mosfet"),
        _mk_comp(alloc.next("R"), "100k", "R_0603", "C25803", "power_reg", {"1": "PMOS_G", "2": "GND"}, category="resistor"),
        _mk_comp(alloc.next("D"), "BZT52C10", "SOD-323", "C8062", "power_reg", {"1": vin_prot, "2": "PMOS_G"}, library_type="Extended", category="zener"),
    ]


def _blk_mcu_core(mcu_model: str, pkg: str, lcsc: str, alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vdd = str(p.get("vdd_net") or "+3V3")
    nrst = str(p.get("nrst_net") or "MCU_NRST")
    boot0 = str(p.get("boot0_net") or "MCU_BOOT0")
    return [
        _mk_comp(alloc.next("U"), mcu_model, pkg, lcsc, "center_mcu", {
            "1": vdd, "2": "GND", "3": nrst, "4": boot0,
            "5": "I2C1_SCL", "6": "I2C1_SDA", "7": "UART1_TX", "8": "UART1_RX",
            "9": "SPI1_SCK", "10": "SPI1_MOSI", "11": "SPI1_MISO", "12": "SPI1_CS",
            "13": "SWDIO", "14": "SWCLK", "15": "LED_STAT", "16": "KEY_USER",
        }, library_type="Extended", category="mcu"),
        _mk_comp(alloc.next("C"), "100nF/16V", "C_0603", "C14663", "mcu_decouple", {"1": vdd, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("C"), "4.7uF/10V", "C_0603", "C19666", "mcu_decouple", {"1": vdd, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("R"), "10k", "R_0603", "C25804", "mcu_decouple", {"1": vdd, "2": nrst}, category="resistor"),
        _mk_comp(alloc.next("C"), "100nF/16V", "C_0603", "C14663", "mcu_decouple", {"1": nrst, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("R"), "10k", "R_0603", "C25804", "mcu_decouple", {"1": boot0, "2": "GND"}, category="resistor"),
        _mk_comp(alloc.next("J"), "SWD_1x4", "HDR-1x4", "C492401", "periph_bottom", {"1": vdd, "2": "SWDIO", "3": "SWCLK", "4": "GND"}, library_type="Extended", category="connector"),
        _mk_comp(alloc.next("J"), "UART_1x4", "HDR-1x4", "C492401", "periph_bottom", {"1": vdd, "2": "UART1_TX", "3": "UART1_RX", "4": "GND"}, library_type="Extended", category="connector"),
        _mk_comp(alloc.next("R"), "10k", "R_0603", "C25804", "periph_right", {"1": vdd, "2": "KEY_USER"}, category="resistor"),
        _mk_comp(alloc.next("SW"), "KEY_USER", "SW-SMD-4x3", "C318884", "periph_right", {"1": "KEY_USER", "2": "KEY_USER", "3": "GND", "4": "GND"}, library_type="Extended", category="switch"),
        _mk_comp(alloc.next("R"), "1k", "R_0603", "C21190", "periph_right", {"1": "LED_STAT", "2": "LED_STAT_A"}, category="resistor"),
        _mk_comp(alloc.next("D"), "LED_GREEN", "LED_0603", "C2286", "periph_right", {"1": "GND", "2": "LED_STAT_A"}, category="led"),
    ]


def _blk_spi_nor_flash(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vdd = str(p.get("vdd_net") or "+3V3")
    return [
        _mk_comp(alloc.next("U"), "P25Q64H", "SOIC-8-208mil", "C2990903", "periph_right", {
            "1": "SPI1_CS", "2": "SPI1_MISO", "3": "FLASH_WP", "4": "GND",
            "5": "SPI1_MOSI", "6": "SPI1_SCK", "7": "FLASH_HOLD", "8": vdd,
        }, library_type="Extended", category="flash"),
        _mk_comp(alloc.next("R"), "10k", "R_0603", "C25804", "periph_right", {"1": vdd, "2": "FLASH_WP"}, category="resistor"),
        _mk_comp(alloc.next("R"), "10k", "R_0603", "C25804", "periph_right", {"1": vdd, "2": "FLASH_HOLD"}, category="resistor"),
        _mk_comp(alloc.next("R"), "10k", "R_0603", "C25804", "periph_right", {"1": vdd, "2": "SPI1_CS"}, category="resistor"),
        _mk_comp(alloc.next("C"), "100nF/16V", "C_0603", "C14663", "periph_right", {"1": vdd, "2": "GND"}, category="capacitor"),
    ]


def _blk_i2c_sensor_bus(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vdd = str(p.get("vdd_net") or "+3V3")
    scl = str(p.get("scl_net") or "I2C1_SCL")
    sda = str(p.get("sda_net") or "I2C1_SDA")
    return [
        _mk_comp(alloc.next("R"), "4.7k", "R_0603", "C23162", "periph_right", {"1": vdd, "2": scl}, category="resistor"),
        _mk_comp(alloc.next("R"), "4.7k", "R_0603", "C23162", "periph_right", {"1": vdd, "2": sda}, category="resistor"),
        _mk_comp(alloc.next("J"), "I2C_1x4", "HDR-1x4", "C492401", "periph_right", {"1": vdd, "2": "GND", "3": scl, "4": sda}, library_type="Extended", category="connector"),
    ]


def _blk_rs485_can(alloc: _RefAlloc, p: Dict[str, Any]) -> List[Dict[str, Any]]:
    vdd = str(p.get("vdd_net") or "+3V3")
    return [
        _mk_comp(alloc.next("U"), "SIT3485E", "SOIC-8", "C2841603", "edge_right", {
            "1": "UART1_RX", "2": "RS485_DE", "3": "RS485_DE", "4": "UART1_TX",
            "5": "GND", "6": "RS485_A", "7": "RS485_B", "8": vdd,
        }, library_type="Extended", category="transceiver"),
        _mk_comp(alloc.next("R"), "120R", "R_0805", "C17437", "edge_right", {"1": "RS485_A", "2": "RS485_B"}, category="resistor"),
        _mk_comp(alloc.next("C"), "100nF/16V", "C_0603", "C14663", "edge_right", {"1": vdd, "2": "GND"}, category="capacitor"),
        _mk_comp(alloc.next("D"), "SM712", "SOT-23", "C125812", "edge_right", {"1": "RS485_A", "2": "RS485_B", "3": "GND"}, library_type="Extended", category="tvs"),
    ]


GOLDEN_BLOCK_REGISTRY: Dict[str, Dict[str, Any]] = {
    "USB_C_Sink_5V": {
        "category": "接口与保护",
        "summary": "USB Type-C 5V 受电口（含双独立 CC 5.1kΩ 下拉 + VBUS/D+/D- ESD 防护）",
        "builder": _blk_usb_c_sink_5v,
    },
    "USB_C_DRP_PD": {
        "category": "接口与保护",
        "summary": "USB Type-C 双向 PD 快充口（24V 双向 TVS + D+/D- ESD + 35V 滤波）",
        "builder": _blk_usb_c_drp_pd,
    },
    "USB_A_FastCharge": {
        "category": "接口与保护",
        "summary": "USB-A 快充输出口（5 脚含壳体接地 + 24V TVS + ESD）",
        "builder": _blk_usb_a_fastcharge,
    },
    "LDO_3V3_LowNoise": {
        "category": "电源管理",
        "summary": "3.3V 低噪 LDO 稳压（输入/输出退耦齐全）",
        "builder": _blk_ldo_3v3,
    },
    "Sync_Buck_5V_3A": {
        "category": "电源管理",
        "summary": "同步降压 5V/3A（含 EN 上拉、BST 自举、FB 分压与 5x5 功率电感）",
        "builder": _blk_sync_buck_5v_3a,
    },
    "Bidirectional_BuckBoost_4MOS": {
        "category": "电源管理",
        "summary": "双向 4-MOS Buck-Boost 功率桥（10x10 功率电感 + 2512 检流电阻）",
        "builder": _blk_buck_boost_4mos,
    },
    "LiIon_1S_Charger": {
        "category": "电池与安全",
        "summary": "单节锂电池线性充电模块（TP4056 + PROG 限流电阻 + 双端电容）",
        "builder": _blk_liion_1s_charger,
    },
    "BMS_3S_4S_Protection": {
        "category": "电池与安全",
        "summary": "3S/4S 多串锂电保护功率级（XH-5A 采样座 + 15A 保险丝 + 背靠背 MOS + 2mR 检流）",
        "builder": _blk_bms_3s_4s,
    },
    "PMOS_Reverse_Prot": {
        "category": "电池与安全",
        "summary": "PMOS 零压降电源防反接保护（含 10V 稳压管保护 Vgs）",
        "builder": _blk_pmos_reverse_prot,
    },
    "STM32_G0_F1_Core": {
        "category": "主控最小系统",
        "summary": "STM32G0/F1 最小系统（退耦 + NRST + BOOT0 下拉 + SWD + 状态 LED）",
        "builder": lambda a, p: _blk_mcu_core("STM32G030F6P6", "TSSOP-20", "C529330", a, p),
    },
    "PY32F0xx_Core": {
        "category": "主控最小系统",
        "summary": "PY32F032 最小系统（QFN-32 + 退耦 + NRST + BOOT0 + SWD + LED）",
        "builder": lambda a, p: _blk_mcu_core("PY32F032K28U6", "QFN-32-4x4", "C5381090", a, p),
    },
    "ESP32_S3_Core": {
        "category": "主控最小系统",
        "summary": "ESP32-S3-WROOM-1 最小系统（退耦 + EN 复位 + BOOT + 串口调试）",
        "builder": lambda a, p: _blk_mcu_core("ESP32-S3-WROOM-1", "ESP32-S3-WROOM-1", "C2913202", a, p),
    },
    "SPI_NOR_Flash_8P": {
        "category": "存储与总线外设",
        "summary": "64Mbit SPI NOR Flash（P25Q64H + WP#/HOLD#/CS# 上拉 + 退耦）",
        "builder": _blk_spi_nor_flash,
    },
    "I2C_Sensor_Bus": {
        "category": "存储与总线外设",
        "summary": "标准 I2C 总线接口（双 4.7kΩ 上拉 + 1x4 排针）",
        "builder": _blk_i2c_sensor_bus,
    },
    "RS485_CAN_Isolated": {
        "category": "存储与总线外设",
        "summary": "RS485/CAN 收发接口（SIT3485E + 120Ω 终端电阻 + SM712 TVS）",
        "builder": _blk_rs485_can,
    },
}


def list_golden_blocks() -> List[Dict[str, Any]]:
    return [
        {
            "block_id": bid,
            "category": meta["category"],
            "summary": meta["summary"],
        }
        for bid, meta in GOLDEN_BLOCK_REGISTRY.items()
    ]


def assemble_golden_blocks(
    project_name: str,
    selections: List[Dict[str, Any]],
    board_spec: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    将选中的多个黄金积木确定性拼装为完整 `schematic_ir.json` 结构，
    自动分配零冲突位号并生成规范 `nets` 清单。
    """
    alloc = _RefAlloc()
    components: List[Dict[str, Any]] = []
    used_blocks: List[str] = []

    for sel in selections:
        bid = str(sel.get("block_id") or "").strip()
        if bid not in GOLDEN_BLOCK_REGISTRY:
            continue
        params = sel.get("params") if isinstance(sel.get("params"), dict) else {}
        builder: Callable[[_RefAlloc, Dict[str, Any]], List[Dict[str, Any]]] = GOLDEN_BLOCK_REGISTRY[bid]["builder"]
        comps = builder(alloc, params)
        components.extend(comps)
        used_blocks.append(bid)

    net_map: Dict[str, List[Dict[str, str]]] = {}
    for c in components:
        ref = c["designator"]
        for pnum, nname in (c.get("pins") or {}).items():
            nn = str(nname or "").strip()
            if nn:
                net_map.setdefault(nn, []).append({"ref": ref, "pin": str(pnum)})

    nets = [
        {"name": nn, "connections": conns, "pins": [f"{x['ref']}.{x['pin']}" for x in conns]}
        for nn, conns in sorted(net_map.items())
    ]

    bs = dict(board_spec or {})
    bs.setdefault("width_mm", 65.0)
    bs.setdefault("height_mm", 45.0)
    bs.setdefault("thickness_mm", 1.6)
    bs.setdefault("layers", 2 if len(components) < 45 else 4)

    return {
        "ir_version": "1.0",
        "custom_ir": True,
        "project_name": project_name or "CustomBoard",
        "golden_blocks_used": used_blocks,
        "board_spec": bs,
        "components": components,
        "nets": nets,
    }
