#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 企业级 PCB 设计规范离线编译器 (60 篇全量入库)

将 `docs/设计规范.pdf`（220 页、60 篇、356 张示意图）一次性离线编译为四份结构化资产：
  1. `config/design_spec_kb/chapters.json`        — 全 60 篇结构化章节正文、页码范围与配图页索引
  2. `config/design_spec_kb/rule_cards.json`      — 按工序(stage)与电路特征(feature_tags)标注的规则卡片库
  3. `config/design_spec_kb/parametric_rules.json`— 可代码化的数值参数表（载流线宽/阻抗/过孔/禁布区/等长/DFM）
  4. `config/design_spec_kb/spec_index.sqlite`    — 轻量 SQLite 全文检索索引（支持中英文毫秒级精查 + 原文页码定位）

说明：
  - 原 PDF 第 48~52 篇《PCB的叠层与阻抗计算》源站抓取为空白页，本编译器自动结合第 03 篇阻抗条款与
    TurboPCB `core/stackup_engine.py`（嘉立创/天博 1~6 层 FR4 叠层与 50Ω/90Ω/100Ω 阻抗标准）补齐，
    确保全书 60 篇无一空白。
  - 配图采用按需渲染缓存机制（`config/design_spec_kb/diagrams_cache/`），不提前铺开 356 张大图，
    保持仓库轻量，同时支持多模态 Agent 随时调取任意页的高清示意图。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from typing import Any, Dict, List, Tuple

import fitz  # PyMuPDF

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PDF_PATH = os.path.join(PLATFORM_ROOT, "docs", "设计规范.pdf")
KB_DIR = os.path.join(PLATFORM_ROOT, "config", "design_spec_kb")


# ==============================================================================
# 60 篇全量元数据结构（工序 stage / 自动路由标签 feature_tags / 严重度 / 机检绑定）
# ==============================================================================
# stages 取值：spec | schematic | placement | routing | dfm
# feature_tags 包含 "always_on" 表示任意单板必生效；其他标签由特征探测器按电路拓扑自动命中
TYPE_C_INTRA_MIL = 6  # 设计规范，第64页，严格小于上限

CHAPTER_META: Dict[int, Dict[str, Any]] = {
    # 一、通用 PCB 布局规范要求
    1: {
        "stages": ["spec", "placement"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "通用布局须遵循 25mil 格点先大后小对齐、预留电源与布线通道、高低压/模数/高低频分区隔离，热敏件远离热源、晶振远离板边(≥10mm)。",
        "auto_check_ids": ["PCB-P0-04", "PCB-P1-01", "PCB-P1-07"],
        "curated_dos": [
            "布局前先按信号流向做模块化预布局并梳理电源树与布线通道，避免器件过密导致电源/关键线绕远。",
            "高电压大电流区与弱信号区严格分离；模拟与数字分区隔离宽度 ≥ 20mil；高频与低频模块隔离 ≥ 3mm。",
            "电解电容、晶振等热敏/敏感器件远离 DC-DC/功率电感等高热源，晶振同层紧贴芯片且距板边 ≥ 10mm。",
            "器件默认距板边 ≥ 5mm（紧凑板须加 5mm 工艺边或严格控制板边禁布区），限高/结构定位件按坐标锁定。",
        ],
        "curated_donts": [
            "严禁非接插件/机械件越出板框，严禁将敏感模拟/晶振紧贴功率开关器件或板边摆放。",
        ],
    },
    2: {
        "stages": ["placement", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "可制造性布局：极性器件摆向统一(≤2种)且按 0°/90° 正交摆放，接插件/压接件/BGA 周边及背面严格预留禁布区，避免大件遮挡小件焊接返修。",
        "auto_check_ids": ["PCB-P0-04", "PCB-P1-01", "PCB-P1-02"],
        "curated_dos": [
            "所有贴片阻容与极性器件严格采用 0°/90° 正交方向摆放，同板极性方向尽量统一（≤ 2 种），降低 SMT 立碑与误贴。",
            "常规后焊连接器同层周边 ≥ 1.5mm、背面 ≥ 2.5mm 禁布；压接连接器同层 3mm 内禁放 >3mm 高器件；BGA 同面周边 ≥ 5mm（紧凑 ≥ 3mm）预留返修禁布区。",
            "波峰焊/回流焊器件排列顺应锡流方向，避免高器件紧贴矮贴片造成阴影虚焊。",
        ],
        "curated_donts": [
            "严禁随意采用非 90° 倍数斜角摆放贴片器件，严禁在 BGA/连接器焊盘返修禁布区内塞放高件或易损陶瓷电容。",
        ],
    },
    # 二、通用 PCB 布线规范要求
    3: {
        "stages": ["spec", "routing", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "线宽须同时满足板厂加工极限(≥4mil，极限≥3mil)、阻抗模板(单端50Ω/差分90Ω或100Ω)与载流温升(10°C温升下 1oz 20mil/A、0.5oz 40mil/A)。",
        "auto_check_ids": ["PCB-P0-01", "PCB-P1-03"],
        "curated_dos": [
            "常规 1oz 信号线宽 ≥ 4mil（2 层非控阻抗板优选 ≥ 8mil），2oz 铜厚 ≥ 6mil；0.5/0.65mm BGA 局部可下探至 3.5mil。",
            "载流按 10°C 温升留余量：1oz 铜厚每 1A 至少 20mil 线宽，0.5oz 每 1A 至少 40mil，大电流优先整块铺铜+多过孔并联。",
            "单端高速/RF 按 50Ω、USB 按 90Ω、HDMI/MIPI/网口按 100Ω 叠层阻抗模型设线宽；音频等模拟信号加粗至 8~15mil。",
        ],
        "curated_donts": [
            "严禁出现 < 3mil 的超极限细线（突破常规板厂蚀刻能力导致断线），严禁大电流电源主干仅用 5mil 细线长距离直连。",
        ],
    },
    4: {
        "stages": ["routing", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "线距满足板厂能力(1oz≥4mil、2oz≥6mil)、关键信号满足 3W 或包地、走线距板边 ≥ 40mil、距螺丝孔 ≥ 1mm、相邻层正交走线、电源层比地层内缩 ≥ 10mil。",
        "auto_check_ids": ["PCB-P0-06", "PCB-P1-01"],
        "curated_dos": [
            "1oz 铜厚线距 ≥ 4mil，2oz 铜厚线距 ≥ 6mil；走线距板边保持 ≥ 40mil（硬底线不得接近铣边露铜），表层走线距定位螺丝孔 ≥ 1mm。",
            "时钟、差分、模拟等关键信号满足 3W 间距或包地处理；相邻信号层采用正交布线减少层间串扰。",
            "电源铜皮相对 GND 层内缩 ≥ 10mil（EMC 20H 推荐地内缩 20mil、电源内缩 60mil），单电源层分割不超过 3~5 种电源且禁哑铃/细长条。",
        ],
        "curated_donts": [
            "严禁走线越出或紧贴板框边缘（铣边切铜短路），严禁在同一电源平面切出细长瓶颈或跨分割走关键高速线。",
        ],
    },
    5: {
        "stages": ["routing", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "布线优选 135° 钝角从焊盘长边中心出线，严禁锐角“酸角”与直角；关键信号禁止跨分割、禁止残桩(Stub)与孤立铜皮，差分对对称紧耦合。",
        "auto_check_ids": ["PCB-P0-03", "PCB-P1-05"],
        "curated_dos": [
            "所有铜层走线优选 135° 钝角拐弯，从 SMD 焊盘长边中心对称出线，拐角距焊盘 ≥ 6mil。",
            "差分对保持等距、同层、对称换层（换层处对称打双 GND 回流过孔），禁止产生信号残桩(Stub)。",
            "表层及内层铺铜移除死铜/孤岛铜皮，大铜面焊盘采用十字花热焊盘（大电流功率焊盘除外）。",
        ],
        "curated_donts": [
            "严禁铜层出现 < 80° 锐角走线（蚀刻积酸“酸角”断线+强阻抗反射），避免 90° 直角拐弯与任意角出线。",
        ],
    },
    6: {
        "stages": ["routing", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "过孔种类控制 ≤ 3 种，常规优选 10/22mil 或 12/24mil（极限钻孔 ≥ 0.2mm / 硬红线 ≥ 0.15mm），信号换层伴随回流地孔，大电流与热焊盘按 2 倍余量打过孔阵。",
        "auto_check_ids": ["PCB-P0-02", "PCB-P1-04"],
        "curated_dos": [
            "同一单板过孔规格尽量不超过 3 种（常用 8/16、10/22、12/24 mil），常规钻孔 ≥ 0.2mm（0.3mm 最佳）、孔环 ≥ 0.125mm。",
            "大电流路径与功率散热焊盘按载流计算的 2 倍数量布置过孔阵列；高速/时钟换层必须在紧邻处补打 GND 回流过孔。",
            "严禁在无塞孔/树脂塞孔工艺时将常规过孔直接打在 SMD 焊盘上（防漏锡虚焊），过孔严禁只连单层产生 Stub。",
        ],
        "curated_donts": [
            "严禁出现钻孔 < 0.15mm 或孔环 < 0.075mm 的破孔/断钻过孔，严禁未沟通盘中孔工艺直接把大过孔打进贴片焊盘。",
        ],
    },
    7: {
        "stages": ["routing"],
        "feature_tags": ["usb", "type_c", "hdmi", "dp", "lvds", "rgblcd", "edp", "mipi", "sd_tf", "camera", "sata_ide", "ethernet", "pcie", "flash", "emmc", "sdram", "ddr", "ddr4", "lpddr4"],
        "severity": "P1",
        "summary": "等长绕线应先优化同组最长线，蛇形线间距 ≥ 3W、振幅满足规范，绕等长优先放在弯折少且远离干扰源的平坦段，总长须计入过孔与封装线长。",
        "auto_check_ids": ["PCB-P1-08"],
        "curated_dos": [
            "先找出同组最长网络并优化至最短路径，其余线以最长线为基准绕等长，差分对内误差通常 ≤ 5mil。",
            "蛇形线平行段间距 ≥ 3W（防自耦合），单段振幅适中且尽量避开接口、DC-DC 与跨分割区域。",
        ],
        "curated_donts": [
            "严禁对不需要等长的普通低速线盲目绕蛇形线增加 EMI，严禁在差分对失配端远离失配点处补偿。",
        ],
    },
    8: {
        "stages": ["placement", "routing"],
        "feature_tags": ["bga"],
        "severity": "P0",
        "summary": "BGA 扇出：最外两圈直接表层出线，内圈通过狗骨过孔十字对齐扇出形成十字布线通道，电源/地引脚优先就近打孔至内电层并在背面合理布置去耦电容。",
        "auto_check_ids": ["PCB-P0-01", "PCB-P0-02"],
        "curated_dos": [
            "BGA 最外两圈引脚优先在表层直接扇出，内圈过孔按四个象限对称“十字走廊”排列以保留内层出线与电源通道。",
            "电源与 GND 球优先直接就近打过孔连至完整内电层，去耦电容紧贴对应电源/地过孔放置。",
        ],
        "curated_donts": [
            "严禁杂乱无章打孔把 BGA 内层电源平面打成“瑞士奶酪”割裂电源载流通道。",
        ],
    },
    # 三、电源 PCB 设计要点
    9: {
        "stages": ["spec", "schematic", "placement", "routing"],
        "feature_tags": ["dcdc"],
        "severity": "P0",
        "summary": "DC-DC 开关电源“心中有环”：高频热回路面积最小化且不换层，滤波电容先大后小紧靠引脚，SW 铜皮最小化防天线辐射，FB 反馈线远离电感/SW，电感下方禁走敏感线。",
        "auto_check_ids": ["R12", "PCB-P0-05", "PCB-P1-03"],
        "curated_dos": [
            "先识别输入电容-上管-下管(续流管)-PGND 的高频电流热回路，同层紧贴放置确保环路面积最小、不打过孔换层。",
            "输入/输出滤波电容按“先大后小”（小容值高频 MLCC 最靠近芯片电源/地脚）依次排布；大电流主路径铺铜+充足过孔。",
            "SW 开关节点铜皮满足载流即可并保持紧凑；FB 采样反馈线远离开关节点与电感，优先从输出电容末端引出。",
            "一体成型屏蔽电感下方所有相邻层严禁走敏感信号线（I2C/SPI/ADC/FB/时钟），功率地(PGND)与模拟地(AGND)单点汇接。",
        ],
        "curated_donts": [
            "严禁对 SW 节点大面积铺铜充当辐射天线，严禁把 FB 采样线或通信总线从功率电感正下方穿过。",
        ],
    },
    10: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["ldo"],
        "severity": "P1",
        "summary": "LDO 线性稳压电源布局紧凑，输入/输出电容按先大后小紧靠管脚，大压差/大电流型号须在散热焊盘铺铜加散热过孔阵，电源路径满足载流。",
        "auto_check_ids": ["R03", "PCB-P1-03"],
        "curated_dos": [
            "LDO 输入/输出去耦电容紧贴 IN/OUT 与 GND 引脚，按先大电容后小电容顺序摆放。",
            "计算功耗 P=(Vin-Vout)×Iout，功耗 ≥ 0.3W 时加大铜皮散热面并在散热焊盘打散热过孔阵导出至底层/内层地。",
        ],
        "curated_donts": [
            "严禁将 LDO 反馈/使能高阻线紧贴 DC-DC 电感或大电流开关线。",
        ],
    },
    11: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["pmu"],
        "severity": "P0",
        "summary": "PMU 多路电源模块须围绕 PMU 呈辐射状分区摆放各路 Buck 电感与输入输出电容，按电流大小优先保障大电流通道，反馈与 I2C 控制线严避电感与 SW 区。",
        "auto_check_ids": ["R03", "R12", "PCB-P0-05"],
        "curated_dos": [
            "PMU 靠近主 SoC 摆放以缩短核心大电流供电路径（VDD_CPU/GPU/LOGIC/DDR），多路 Buck 电感紧靠对应 SW 引脚不互相串扰。",
            "PMU 内部各路输入/输出电容紧靠芯片引脚放置，GND 散热中心焊盘打满散热地过孔阵直连完整地层。",
        ],
        "curated_donts": [
            "严禁将 PMU 的 I2C 控制线、RTC 晶振或反馈线穿行于多路 Buck 电感下方。",
        ],
    },
    # 四、常用接口 PCB 布局布线要求 (12~33)
    12: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["usb"],
        "severity": "P0",
        "summary": "USB2.0/3.0 接口靠板边放置，防护按 ESD→共模电感→阻容 顺序紧贴接口，差分阻抗控 90Ω±10%、对内等长通则 ≤5mil（Type-C 接口见第64页专条）、完整参考地不跨分割。",
        "auto_check_ids": ["R06", "R15", "PCB-P1-06", "PCB-P1-08"],
        "curated_dos": [
            "USB 座子靠板边摆放，防护器件严格按「USB接口 → ESD(TVS) → 共模电感 → 串阻/耦合电容 → 主芯片」一字型靠近接口。",
            "USB D+/D- 与 USB3.0 TX/RX 差分阻抗严格控 90Ω±10%，第12章对内等长通则 ≤ 5mil（Type-C 接口见第64页专条），下方保持完整 GND 参考平面、全程 3W 间距。",
            "USB3.0 TX 交流耦合电容（0.1uF 0402/0201）对称紧靠接口或按手册要求摆放，尽量减少换层（换层必加伴随地孔）。",
        ],
        "curated_donts": [
            "严禁把 ESD 放到主芯片旁而非接口旁，严禁 USB 差分线出现残桩(Stub)或跨电源/地平面分割。",
        ],
    },
    13: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["type_c"],
        "severity": "P0",
        "summary": "Type-C 接口靠板边，ESD→共模电感→阻容紧靠接口，6 对差分线控 90Ω±10% 且完整参考地，CC1/CC2 加粗防护，VBUS 按实际 PD 电流(最高 5A)铺铜加粗。",
        "auto_check_ids": ["R06", "R15", "PCB-P1-03", "PCB-P1-06", "PCB-P1-08"],
        "curated_dos": [
            "ESD 与共模电感紧靠 Type-C 接口并按 ESD→共模电感→阻容 顺序排列，TX 耦合电容靠近 Type-C 座子，尽量不打孔换层。",
            f"Type-C 的 D+/D- 及高速 TX/RX1-2 差分线控 90Ω±10%、对内等长误差 < {TYPE_C_INTRA_MIL}mil（第64页）、保持连续完整 GND 参考平面，与其他信号 ≥ 3W 隔离。",
            "VBUS 路径按最大 PD 电流（3A/5A）采用宽铜皮+多过孔；CC1/CC2 独立走线避免受大电流 VBUS 串扰。",
        ],
        "curated_donts": [
            "严禁将 CC1/CC2 短接共用同一颗 5.1k 下拉电阻，严禁高速差分线跨分割或在 ESD 焊盘引出 T 型残桩。",
        ],
    },
    14: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["hdmi"],
        "severity": "P0",
        "summary": "HDMI 接口靠板边，ESD/防倒灌/5V供电靠近接口，TMDS 四对差分控 100Ω±10%、对内等长 ≤5mil、对间等长、参考平面完整，串阻/ESD 焊盘按需隔层参考防残桩。",
        "auto_check_ids": ["R15", "PCB-P1-06", "PCB-P1-08"],
        "curated_dos": [
            "HDMI 座子靠板边，低结电容 ESD 阵列紧靠座子摆放，信号直穿 ESD 焊盘无残桩(Stub)。",
            "TMDS 3 组数据 + 1 组时钟差分控 100Ω±10%，对内等长 ≤ 5mil，对间等长满足 HDMI 规格，下方完整地参考层，包地地孔间距 ≤ 150mil。",
            "5V 供电防倒灌与 DDC(I2C)/HPD 电平转换电路靠近座子放置。",
        ],
        "curated_donts": [
            "严禁 TMDS 差分线跨平面分割或把 ESD 远离座子放置。",
        ],
    },
    15: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["dp"],
        "severity": "P0",
        "summary": "DP1.4 接口靠板边，耦合电容/共模电感/ESD 紧贴 DP 座，高速差分控 100Ω±10%（AUX 100Ω），机壳地与数字地隔离 ≥ 2mm 并单点连接。",
        "auto_check_ids": ["R15", "PCB-P1-06", "PCB-P1-08"],
        "curated_dos": [
            "DP 差分耦合电容（0.1uF 小封装）、共模电感与 ESD 紧贴 DP 座按顺序一字摆放，缩短高速差分线长。",
            "DP Main Link 4 对差分与 AUX 差分均控 100Ω±10%，对内等长 ≤ 5mil，完整 GND 参考面，机壳地与数字地隔离 2mm 单点连接。",
        ],
        "curated_donts": [
            "严禁差分耦合电容不对称摆放或下方未做阻抗连续优化。",
        ],
    },
    16: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["lvds"],
        "severity": "P1",
        "summary": "LVDS 差分对控 100Ω±10%，接收端紧贴 100Ω 终端匹配电阻，对内等长 ≤5mil、对间等长 ≤50mil，全程 3W 间距并远离干扰源。",
        "auto_check_ids": ["R15", "PCB-P1-08"],
        "curated_dos": [
            "LVDS 数据与时钟差分均按 100Ω±10% 控阻抗，终端 100Ω 电阻紧贴接收端引脚放置。",
            "差分对内等长 ≤ 5mil，时钟与数据对间等长 ≤ 50mil，尽量同层少换层并保持完整地参考平面。",
        ],
        "curated_donts": [
            "严禁将 LVDS 差分线拆散绕行或跨平面分割。",
        ],
    },
    17: {
        "stages": ["placement", "routing"],
        "feature_tags": ["rgblcd"],
        "severity": "P1",
        "summary": "RGB LCD 并行显示接口靠近板边，主控与座子尽量缩短距离，PCLK 优先包地且与其他信号 3W 隔离，RGB 数据与控制总线按组同层等长，串阻靠近源端。",
        "auto_check_ids": ["PCB-P1-08"],
        "curated_dos": [
            "RGB 并行数据/控制线串联端接匹配电阻（22~33Ω）靠近主控源端放置，抑制并行总线振铃与 EMI。",
            "PCLK 时钟线单独包地处理并保持 ≥ 3W 间距，RGB 数据线以 PCLK 为基准组内等长，背光升压电路远离信号线。",
        ],
        "curated_donts": [
            "严禁背光 LED 升压电感/开关回路紧贴 RGB 数据线或 PCLK 走线。",
        ],
    },
    18: {
        "stages": ["placement", "routing"],
        "feature_tags": ["edp"],
        "severity": "P0",
        "summary": "eDP 显示接口靠板边远离干扰源，主控与接口尽量缩短走线，差分阻抗 100Ω±10%，耦合电容对称靠近座子，对内等长 ≤5mil、完整参考地。",
        "auto_check_ids": ["R15", "PCB-P1-08"],
        "curated_dos": [
            "eDP 高速差分与 AUX 均控 100Ω±10%，交流耦合电容采用小封装对称靠近连接器摆放。",
            "差分对内等长 ≤ 5mil，连续完整 GND 参考层，少换层且换层必配对称地过孔。",
        ],
        "curated_donts": [
            "严禁背光升压或大功率 DC-DC 布置在 eDP 差分走线正下方或邻近。",
        ],
    },
    19: {
        "stages": ["placement", "routing"],
        "feature_tags": ["mipi"],
        "severity": "P0",
        "summary": "MIPI DSI/CSI 高速差分控 100Ω±10%，主控与 FPC 座尽量缩短，对内等长 ≤5mil、对间等长 ≤25mil，下方必须连续 GND 参考层且 ≥3W 隔离。",
        "auto_check_ids": ["R15", "PCB-P1-08"],
        "curated_dos": [
            "MIPI 差分线严格控 100Ω±10%，紧耦合对称走线，对内误差 ≤ 5mil，Lane 间相对时钟误差 ≤ 25mil。",
            "MIPI 全程须有完整无割裂 GND 参考层，远离 DC-DC/RF/时钟等干扰源，差分对间距离 ≥ 3W。",
        ],
        "curated_donts": [
            "严禁 MIPI 信号跨越参考地平面分割缝隙或频繁换层无回流地孔。",
        ],
    },
    20: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["sd_tf"],
        "severity": "P1",
        "summary": "SD/TF 卡座靠板边，ESD 靠近卡座，CLK 线包地且 3W 隔离，CMD/DAT0~3 相对 CLK 等长（≤50~100mil），上拉电阻与退耦电容靠近卡座，卡座金属壳良好接地。",
        "auto_check_ids": ["PCB-P1-06"],
        "curated_dos": [
            "SD/TF 卡座靠板边便于插拔，ESD 与电源去耦电容靠近卡座，金属外壳多点就近接 GND。",
            "SD_CLK 全程包地或 ≥ 3W 隔离，SD_CMD/DAT0~3 与 SD_CLK 同层成组走线并控等长，单端阻抗约 50Ω。",
        ],
        "curated_donts": [
            "严禁 SD_CLK 与高速切换电源线平行紧贴走线。",
        ],
    },
    21: {
        "stages": ["placement", "routing"],
        "feature_tags": ["sim"],
        "severity": "P1",
        "summary": "SIM 卡座靠板边，ESD 与退耦电容紧贴卡座焊盘，SIM 信号成组同层走线并远离 RF 天线与高频干扰源，走线包地。",
        "auto_check_ids": ["PCB-P1-06"],
        "curated_dos": [
            "SIM 卡 ESD 与 100nF/33pF 滤波电容紧贴卡座引脚放置，信号成组走线并包地隔离。",
            "SIM 卡走线严格远离射频功放、天线馈线与开关电源。",
        ],
        "curated_donts": [
            "严禁将 SIM 卡走线穿过射频天线净空区或紧贴大电流开关回路。",
        ],
    },
    22: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["camera"],
        "severity": "P1",
        "summary": "Camera 摄像头 AVDD/DOVDD/DVDD 三路电源独立供电退耦，MIPI 控 100Ω 等长或 DVP 并行线以 PCLK/MCLK 为核心包地隔离，远离 RF 与开关电源。",
        "auto_check_ids": ["R15"],
        "curated_dos": [
            "摄像头 AVDD（模拟）、DOVDD（IO）、DVDD（数字核）独立供电并在模组接口旁分别配置去耦电容。",
            "MCLK/PCLK 时钟线必须包地并 3W 隔离；MIPI CSI 按 100Ω 差分等长布线，DVP 数据线成组等长。",
        ],
        "curated_donts": [
            "严禁把模拟 AVDD 与数字高频噪声电源混用而无磁珠/独立 LDO 隔离。",
        ],
    },
    23: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["sata_ide"],
        "severity": "P0",
        "summary": "SATA 高速差分控 100Ω±10%，交流耦合电容(10nF)对称紧靠连接器或 IC，对内等长 ≤5mil，全程完整参考层、最多不超过 2 个过孔且必配双地孔。",
        "auto_check_ids": ["R15", "PCB-P1-08"],
        "curated_dos": [
            "SATA TX/RX 差分控 100Ω±10%，对内等长 ≤ 5mil，交流耦合电容采用 0402/0201 对称放置并按需挖空下方参考层减小寄生电容。",
            "SATA 走线尽量同层直连，避免换层；必要换层时每个信号过孔旁对称布 GND 回流过孔。",
        ],
        "curated_donts": [
            "严禁 SATA 差分对跨平面分割或引入过长 Stub。",
        ],
    },
    24: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["ethernet"],
        "severity": "P0",
        "summary": "百兆/千兆网口按「RJ45 → 变压器 → PHY → 主芯片」一字布局，变压器下方及原副边之间所有层挖空禁铜（隔离 ≥ 2mm），MDI 差分控 100Ω 等长，Bob-Smith 匹配与高压电容接地规范。",
        "auto_check_ids": ["R14", "R15", "PCB-P1-06", "PCB-P1-08"],
        "curated_dos": [
            "严格按 RJ45 → 隔离变压器 → PHY → MAC 一字型就近布局；PHY 复位远离 TX/RX 与时钟。",
            "网口变压器下方所有层挖空铺铜（禁止走线与敷铜），RJ45 机壳地(PGND)与系统数字地(GND)严格隔离 ≥ 2mm 并经 1nF/2kV 高压电容连接。",
            "MDI 差分线控 100Ω±10%，对内等长 ≤ 5mil、对间等长 ≤ 50mil；中心抽头退耦电容紧靠变压器引脚。",
        ],
        "curated_donts": [
            "严禁系统数字 GND 铜皮侵入变压器隔离带或直接短接 RJ45 机壳地（破坏 1500V 耐压隔离与浪涌防护）。",
        ],
    },
    25: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["rs232_can_485"],
        "severity": "P1",
        "summary": "RS232/CAN/RS485 接口收发器靠近连接器，防护按 接口→TVS/GDT→自恢复保险丝/共模电感→收发器 顺序摆放，CAN/RS485 差分控 120Ω（含终端电阻）并做好隔离爬电。",
        "auto_check_ids": ["R15", "R16", "PCB-P1-06"],
        "curated_dos": [
            "防护链按「端子 → 气体放电管/TVS → 保险丝/共模电感 → 120Ω 终端电阻 → 收发芯片」直线靠近接口布置。",
            "CAN_H/CAN_L 与 RS485 A/B 紧耦合差分走线（目标差分阻抗 120Ω），总线端预留 120Ω 端接电阻及共模滤波；隔离型收发器原副边禁止跨桥走线与敷铜。",
        ],
        "curated_donts": [
            "严禁将 TVS 浪涌路径绕过端子后方再回走，严禁隔离型 CAN/485 芯片底部跨接原副边地铜皮。",
        ],
    },
    26: {
        "stages": ["placement", "routing"],
        "feature_tags": ["rca"],
        "severity": "P1",
        "summary": "RCA 音视频座靠板边，TVS/滤波器件紧靠座子，视频通道控 75Ω 单端阻抗、音频通道加粗包地并远离数字与开关电源干扰。",
        "auto_check_ids": ["PCB-P1-06"],
        "curated_dos": [
            "复合视频/分量视频 RCA 走线控 75Ω 阻抗、短直并完整包地；模拟音频 RCA 线宽 ≥ 10~15mil 并远离数字高速线与 DC-DC。",
            "TVS 与滤波器件紧靠 RCA 端子放置，避免形成 Stub。",
        ],
        "curated_donts": [
            "严禁将模拟 RCA 音视频线与开关电源/高速时钟并行长距离布线。",
        ],
    },
    27: {
        "stages": ["placement", "routing"],
        "feature_tags": ["vga"],
        "severity": "P1",
        "summary": "VGA 接口靠近转换芯片一字/L 型布局，R/G/B 模拟线控 75Ω 阻抗、加粗等长且全程包地，TVS 紧靠座子无 Stub 且每个地脚至少 2 个地过孔。",
        "auto_check_ids": ["PCB-P1-06"],
        "curated_dos": [
            "VGA 转换芯片与座子紧邻一字或 L 型摆放，R/G/B 模拟视频线控 75Ω、相互 3W 隔开并包地，75Ω 端接电阻紧靠座子。",
            "TVS 紧靠 VGA 座且无 Stub，每个 TVS 接地引脚至少打 2 个 0.2/0.4mm 地过孔直连地平面。",
        ],
        "curated_donts": [
            "严禁 R/G/B 模拟线跨分割或紧贴行场同步/数字电源线。",
        ],
    },
    28: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["pcie"],
        "severity": "P0",
        "summary": "PCIe / MiniPCIe 采用 4/6 层以上叠层，差分阻抗控 85Ω±10%（部分规范 100Ω），TX 交流耦合电容对称靠近接口，对内等长 ≤5mil，完整参考地与换层双地孔。",
        "auto_check_ids": ["R15", "PCB-P0-05", "PCB-P1-08"],
        "curated_dos": [
            "PCIe 高速差分控 85Ω±10%（REFCLK 85/100Ω），对内等长 ≤ 5mil，少换层且每对换层过孔旁对称布 GND 回流过孔。",
            "TX 耦合电容选用小封装（0402/0201）对称摆放靠近连接器，≥8Gbps 速率时焊盘下方参考层挖空隔层参考。",
        ],
        "curated_donts": [
            "严禁在双层板上强行布高速 PCIe 差分对，严禁高速差分跨平面分割。",
        ],
    },
    29: {
        "stages": ["placement", "routing"],
        "feature_tags": ["optical"],
        "severity": "P0",
        "summary": "SFP/光口模块靠板边结构定位，高速 TX/RX 差分控 100Ω±10% 且对内等长 ≤5mil，金属笼子多点打地孔接保护地，电源经磁珠滤波靠近引脚。",
        "auto_check_ids": ["R15", "PCB-P1-08"],
        "curated_dos": [
            "光口金属笼子屏蔽脚密打地过孔就近接机壳地/主地，高速差分线控 100Ω±10%、对称短直、换层伴随双地孔。",
            "光模块 3.3V 供电经磁珠+多级退耦电容滤波且紧靠连接器供电脚。",
        ],
        "curated_donts": [
            "严禁光模块高速差分走线受低速 I2C/控制线或大电流开关电源串扰。",
        ],
    },
    30: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["optocoupler"],
        "severity": "P0",
        "summary": "光耦隔离模块：原副边信号严禁交叉，沿光耦中心丝印绘制全层禁布区隔离两端走线与铜皮，底层不得在光耦丝印框内摆放器件。",
        "auto_check_ids": ["R14"],
        "curated_dos": [
            "光耦原边与副边信号分别沿两侧走线，沿光耦中心线全层挖空禁止铺铜与布线以保障绝缘爬电距离。",
            "若底层需布局器件，严禁侵入光耦丝印投影框内。",
        ],
        "curated_donts": [
            "严禁将光耦原边地与副边隔离地直接连在一起，严禁任何铜皮/信号线横穿光耦隔离缝。",
        ],
    },
    31: {
        "stages": ["placement", "routing"],
        "feature_tags": ["audio"],
        "severity": "P1",
        "summary": "音频接口模拟区与数字区隔离，麦克风/耳机模拟线加粗包地并采用完整地参考，TVS 紧靠座子，远离电感、RF 与高频数字线。",
        "auto_check_ids": ["PCB-P1-06"],
        "curated_dos": [
            "模拟音频走线线宽 ≥ 8~15mil 并全程包地（MIC 差分紧耦合对称），相邻层为完整无噪地平面。",
            "音频 Codec 模拟供电与数字供电独立滤波，AGND 与 DGND 单点汇接，远离开关电源电感与 RF。",
        ],
        "curated_donts": [
            "严禁音频模拟线从 DC-DC 电感、Wi-Fi 天线或高速总线下方穿过。",
        ],
    },
    32: {
        "stages": ["placement", "routing"],
        "feature_tags": ["amp"],
        "severity": "P1",
        "summary": "功放模块呈一字型短直布局，输出磁珠/LC 滤波紧靠功放引脚，喇叭输出线加粗对称走线，输入模拟线远离大电流功放输出与电源电感。",
        "auto_check_ids": ["PCB-P1-03", "PCB-P1-06"],
        "curated_dos": [
            "音频链路一字型布局，D 类功放输出磁珠/LC 滤波器紧贴功放输出引脚以抑制辐射 EMI。",
            "SPK+/SPK- 输出按功放功率加粗对称紧耦合走线，功放电源退耦大电容紧靠芯片 PVDD 引脚。",
        ],
        "curated_donts": [
            "严禁将功放输入弱信号线与 SPK 强开关输出线并行耦合。",
        ],
    },
    33: {
        "stages": ["spec", "placement", "routing"],
        "feature_tags": ["rf_wifi_bt"],
        "severity": "P0",
        "summary": "Wi-Fi/蓝牙/RF 射频电路远离数字高速干扰源，天线净空区全层严禁铺铜走线，RF 馈线表层 50Ω 阻抗（可隔层参考）加粗短直包地密打地孔，Π 型匹配紧靠天线座。",
        "auto_check_ids": ["PCB-P0-05"],
        "curated_dos": [
            "天线区域按规格书要求留足全层净空区（严禁铺铜、走线或摆金属件），Π 型匹配网络紧靠天线座呈直线无拐角摆放。",
            "50Ω 射频走线走表层、禁止换层、短直圆弧/135° 出线、两侧包地并密集打 GND 屏蔽过孔（间距 ≤ λ/20，常取 50~100mil）。",
            "RF 晶体同层紧靠芯片且包地，Wi-Fi/BT 模块整体远离 DDR、HDMI、USB、DC-DC 与喇叭。",
        ],
        "curated_donts": [
            "严禁在 PCB 板载天线/陶瓷天线净空区下方任何一层铺铜或走线，严禁 RF 馈线走直角或打孔换层。",
        ],
    },
    # 五、其他 PCB 模块电路 (34~35)
    34: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["clock", "always_on"],
        "severity": "P0",
        "summary": "时钟/晶振电路优先布局：同层紧贴主芯片、距板边 ≥10mm、远离接口与热源，全程包地(每 200~300mil 打地孔)，晶振正下方所有层禁走线。",
        "auto_check_ids": ["R13", "PCB-P1-07"],
        "curated_dos": [
            "无源晶振及负载电容与主芯片同层紧贴放置（禁止打孔换层），距板边 ≥ 10mm 且远离外接接口、DC-DC 与高热器件。",
            "晶体与高速时钟走线全程包地，包地线每 200~300mil 打一个 GND 过孔；晶振下方所有层严禁走任何信号线。",
            "超过 1 inch 的时钟线优先走内层立体包地，与其它信号 ≥ 5W（或至少 3W）隔离且禁止跨分割。",
        ],
        "curated_donts": [
            "严禁在晶振正下方走线，严禁将晶振摆在板边或接插件旁导致 ESD 死机/停振。",
        ],
    },
    35: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["reset", "always_on"],
        "severity": "P0",
        "summary": "复位(RESETn)电路远离板边/金属接口及 DC-DC/RF 干扰源，滤波电容紧贴芯片复位脚（信号先过电容再进引脚），复位按键 TVS 紧靠按键。",
        "auto_check_ids": ["R08", "R16"],
        "curated_dos": [
            "RESETn 复位滤波电容紧贴主芯片复位引脚，走线拓扑严格为「上拉/按键 → TVS(近按键) → RC滤波电容(近芯片) → 芯片复位脚」。",
            "复位信号远离板边、金属接插件、DC-DC 开关节点与 RF 走线；长走线需包地屏蔽防误复位。",
        ],
        "curated_donts": [
            "严禁 NRST/RESETn 引脚悬空，严禁将复位线从 DC-DC 电感旁或板边长距离绕行。",
        ],
    },
    # 六、常用存储器布局布线要求 (36~41)
    36: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["flash"],
        "severity": "P1",
        "summary": "SPI/QSPI/NAND Flash 靠近主控同层放置，时钟线包地隔离且远离干扰源，串阻靠近源端，WP#/HOLD# 明确上拉防悬空，数据线成组等长。",
        "auto_check_ids": ["R05"],
        "curated_dos": [
            "Flash 靠近主控放置以缩短高速总线长度，电源退耦电容紧靠 VCC 引脚；SPI Flash 的 WP#/HOLD# 禁止悬空。",
            "SPI/QSPI CLK 包地或 ≥ 3W 隔离，高速 QSPI/NAND 数据线成组走线并控制组内等长，源端串阻靠近主控。",
        ],
        "curated_donts": [
            "严禁 Flash 的 WP#/HOLD# 引脚浮空导致写入异常或随机锁死。",
        ],
    },
    37: {
        "stages": ["placement", "routing"],
        "feature_tags": ["emmc"],
        "severity": "P1",
        "summary": "eMMC 靠近 SoC 放置，CMD/DAT0~7/DS/CLK 单端控 50Ω、以 CLK 为基准严格等长（HS200/HS400 需精确匹配），CLK 与 Data Strobe 包地隔离，VCC/VCCQ 退耦电容紧贴球脚。",
        "auto_check_ids": ["PCB-P1-08"],
        "curated_dos": [
            "eMMC 靠近主控布局，VCC 与 VCCQ 各电源域退耦电容紧贴 BGA 电源球放置；CLK 线包地并 ≥ 3W 隔离。",
            "CLK/CMD/DAT0~7/DS 单端阻抗控 50Ω，同层成组走线并严格控制组内等长（HS400 对 DS 尤为敏感），禁止跨分割。",
        ],
        "curated_donts": [
            "严禁 eMMC 高速数据与时钟线跨参考层分割。",
        ],
    },
    38: {
        "stages": ["placement", "routing"],
        "feature_tags": ["sdram"],
        "severity": "P1",
        "summary": "SDRAM 靠近主控对称摆放，数据线按字节组(DQ0~7/DQM/DQS)等长，地址/控制与时钟成组等长，滤波电容紧靠每组电源脚。",
        "auto_check_ids": ["PCB-P1-08"],
        "curated_dos": [
            "单/双片 SDRAM 相对主控对称紧贴摆放，滤波电容紧贴 IC 电源管脚。",
            "CLK 时钟线包地隔离，地址/控制与数据总线按组控等长与 50Ω 单端阻抗。",
        ],
        "curated_donts": [
            "严禁 SDRAM 总线绕远或跨平面分割。",
        ],
    },
    39: {
        "stages": ["spec", "placement", "routing"],
        "feature_tags": ["ddr"],
        "severity": "P0",
        "summary": "DDR/DDR2/DDR3 须采用多层完整参考平面，地址/命令采用 Fly-by 或 T 型拓扑，DQ/DQS 同字节组同层严控等长(±20mil)，CLK 差分 100Ω 且比数据/地址长，VREF 宽线加滤波隔离。",
        "auto_check_ids": ["PCB-P0-05", "PCB-P1-08"],
        "curated_dos": [
            "DDR3 地址/命令/时钟采用 Fly-by 拓扑并在末端做 VTT 端接；单端阻抗 50Ω、时钟/DQS 差分阻抗 100Ω。",
            "DQ/DM 与对应 DQS 同层走线，同字节组内等长误差 ≤ ±20mil；VREF 基准线宽 ≥ 15~20mil、间距 ≥ 20mil 且配退耦电容。",
            "所有 DDR 信号必须有完整连续参考层，换层加就近回流地过孔，满足 3W 间距。",
        ],
        "curated_donts": [
            "严禁同组 DQ 与 DQS 跨不同参考层分割，严禁 VREF 靠近高速翻转信号受串扰。",
        ],
    },
    40: {
        "stages": ["spec", "placement", "routing"],
        "feature_tags": ["ddr4"],
        "severity": "P0",
        "summary": "DDR4(1.2V) 严格控制阻抗(单端 40~50Ω / 差分 80~100Ω)、Fly-by 地址命令拓扑与精密组内等长，VDDQ/VPP 完整电源平面与高密度退耦，严格控串扰(≥3W)。",
        "auto_check_ids": ["PCB-P0-05", "PCB-P1-08"],
        "curated_dos": [
            "DDR4 地址/命令采用 Fly-by 拓扑配 VTT 端接，同一 Byte Lane 内 DQ/DQS/DBI 同层布线、严控组内等长与对内 ≤ 5mil。",
            "1.2V VDDQ 与 2.5V VPP 独立完整供电与充足低 ESL 退耦电容，所有高速信号参考完整 GND 层禁止跨分割。",
        ],
        "curated_donts": [
            "严禁 DDR4 跨分割走线或将同字节组 DQ 与 DQS 分散到无回流孔的不同层。",
        ],
    },
    41: {
        "stages": ["spec", "placement", "routing"],
        "feature_tags": ["lpddr4"],
        "severity": "P0",
        "summary": "LPDDR4(1.1V/0.6V LVSTL) 紧贴 SoC 布局，按通道(ChA/ChB)独立对称走线，单端 50Ω/差分 100Ω，严格执行 Byte 内等长(≤10~15mil)与完整 GND 参考平面。",
        "auto_check_ids": ["PCB-P0-05", "PCB-P1-08"],
        "curated_dos": [
            "LPDDR4 尽量紧靠主控布局以缩短通道总长，按双通道独立分区对称走线，减少过孔数量。",
            "时钟 CK/WCK 与 DQS 差分控 100Ω、对内等长 ≤ 5mil；同 Byte 内 DQ/DMI 相对 DQS 严格等长且全程完整 GND 参考。",
        ],
        "curated_donts": [
            "严禁 LPDDR4 跨平面分割或把低摆幅 0.6V 信号紧贴开关电源走线。",
        ],
    },
    # 七、8Gbps 及以上高速信号布线 (42~47)
    42: {
        "stages": ["routing"],
        "feature_tags": ["high_speed_8g", "bga"],
        "severity": "P1",
        "summary": "≥8Gbps 高速信号在 BGA 焊盘区域需挖空正下方 L2 参考层减小焊盘寄生电容；低于 8Gbps 一般无需挖空。",
        "auto_check_ids": [],
        "curated_dos": [
            "仅对工作速率 ≥ 8Gbps 的高速差分通道，在 BGA 焊盘正下方挖空 L2 参考层并隔层参考 L3，减小阻抗跌落。",
        ],
        "curated_donts": [
            "不要对 < 8Gbps 的中低速信号盲目挖空 BGA 下方参考地层导致回流劣化。",
        ],
    },
    43: {
        "stages": ["routing"],
        "feature_tags": ["high_speed_8g"],
        "severity": "P1",
        "summary": "≥8Gbps 差分对须防范玻纤编织效应（Fiber Weave Effect），推荐采用 10° 锯齿/斜角走线或选用扁平玻璃布（如 1067/1078）并避免长距离严格平行于经纬纱。",
        "auto_check_ids": [],
        "curated_dos": [
            "超高速差分对采用 10° 轻微折线走线或指定低 Skew 扁平玻纤板材，消除差分对内相位偏斜。",
        ],
        "curated_donts": [
            "严禁 ≥ 8Gbps 长差分对在普通稀疏玻纤(106/1080)上无补偿直线长距离平行于板边走线。",
        ],
    },
    44: {
        "stages": ["routing"],
        "feature_tags": ["high_speed_8g", "pcie", "usb", "type_c", "hdmi", "dp", "sata_ide", "optical"],
        "severity": "P1",
        "summary": "高速差分换层尽量少打孔，必须换层时紧邻信号孔对称添加双 GND 回流过孔，合理控制反焊盘(Anti-pad)与过孔中心距，≥8Gbps 建议背钻或仿真优化。",
        "auto_check_ids": ["PCB-P0-02"],
        "curated_dos": [
            "差分信号换层时两个信号过孔严格对称并紧邻加设 2~4 个 GND 回流过孔，控制合理反焊盘以维持差分阻抗连续。",
            "多板层常规优先 0.25/0.51mm 过孔；≥ 8Gbps 需去除残桩(Stub)或仿真优化过孔结构。",
        ],
        "curated_donts": [
            "严禁高速差分对单边不对称换层或换层处缺失 GND 回流过孔。",
        ],
    },
    45: {
        "stages": ["placement", "routing"],
        "feature_tags": ["high_speed_8g", "pcie", "type_c", "dp", "sata_ide", "edp"],
        "severity": "P1",
        "summary": "高速交流耦合电容优先选小封装(0201/0402)成对对称放置，IC-to-IC 靠近接收端或按协议指定位置，≥8Gbps 在电容焊盘下方挖空 L2 参考层隔层参考。",
        "auto_check_ids": [],
        "curated_dos": [
            "差分隔直电容优先选用 0402/0201 小封装并对称齐平摆放，减少阻抗不连续。",
            "速率 ≥ 8Gbps 时，按叠层对耦合电容焊盘正下方 L2 参考层挖空，参考 L3 完整地层。",
        ],
        "curated_donts": [
            "严禁差分对两颗耦合电容错位一前一后摆放或使用过大 0805 封装。",
        ],
    },
    46: {
        "stages": ["placement", "routing"],
        "feature_tags": ["high_speed_8g", "usb", "type_c", "hdmi", "dp"],
        "severity": "P1",
        "summary": "高速 ESD 器件必须选超低结电容型号，紧靠连接器并位于任何串联器件之前，信号直穿焊盘无残桩；≥8Gbps 时按需挖空 ESD 焊盘下方参考层。",
        "auto_check_ids": ["PCB-P1-06"],
        "curated_dos": [
            "高速通道 ESD 选型须满足低寄生电容（如 ≤ 0.3~0.5pF），紧贴连接器摆在最前端，走线直穿焊盘无 Stub。",
            "速率 ≥ 8Gbps 时对 ESD 焊盘下方做参考层挖空优化阻抗。",
        ],
        "curated_donts": [
            "严禁把大结电容普通 TVS 接到 USB3/Type-C/HDMI/PCIe 高速差分线上导致眼图闭合。",
        ],
    },
    47: {
        "stages": ["placement", "routing"],
        "feature_tags": ["high_speed_8g", "type_c", "hdmi", "dp", "pcie"],
        "severity": "P1",
        "summary": "高速连接器焊盘从中心出线，每个地焊盘紧邻打 ≥2 个地通孔，≥8Gbps 高速接口按叠层挖空连接器焊盘正下方 L2 地层以减小焊盘容性突变。",
        "auto_check_ids": [],
        "curated_dos": [
            "连接器高速引脚从焊盘中心对称出线，每个连接器 GND 焊盘紧邻至少打 2 个地通孔。",
            "速率 ≥ 8Gbps 时按叠层对高速连接器信号焊盘正下方挖空 L2 参考层做隔层参考。",
        ],
        "curated_donts": [
            "严禁连接器接地引脚仅靠一根细走线远距离接地。",
        ],
    },
    # 八、PCB 叠层与阻抗计算 (48~52，原 PDF 为空白页，由 TurboPCB 叠层引擎 + CH03 补齐)
    48: {
        "stages": ["spec"],
        "feature_tags": ["impedance"],
        "severity": "P1",
        "summary": "高频/高速信号上升沿变陡后走线呈现传输线特性，阻抗失配将引发信号反射、振铃与眼图闭合，因此高速接口与 RF 必须做受控阻抗设计。",
        "auto_check_ids": [],
        "supplement_text": (
            "【由 TurboPCB 叠层与阻抗规范补齐（原 PDF 第 48 篇源站为空白页）】\n"
            "1、当信号走线电气长度大于信号上升沿对应长度的 1/6（通常速率 ≥ 50MHz 或上升沿 ≤ 1ns）时，PCB 走线必须按传输线对待。\n"
            "2、若驱动端、传输线与接收端特征阻抗不匹配，将在阻抗突变处（换层、分支 Stub、跨分割、大焊盘）产生反射与振铃，导致误码及 EMI 超标。\n"
            "3、工程上通过选定标准叠层板材、控制介质厚度 H、铜厚 T 与线宽 W/线距 S 实现受控特征阻抗（允许公差通常 ±10%）。"
        ),
        "curated_dos": [
            "凡含 USB/Type-C/HDMI/MIPI/Ethernet/PCIe/DDR/RF 等高速或射频接口，方案冻结阶段即明确受控阻抗需求与标准叠层代码。",
        ],
        "curated_donts": [
            "严禁在未指定阻抗叠层的情况下凭感觉用 2 层板默认线宽硬画高速差分。",
        ],
    },
    49: {
        "stages": ["spec", "placement", "routing"],
        "feature_tags": ["always_on", "impedance"],
        "severity": "P0",
        "summary": "叠层核心原则：4/6 层板至少保证 1 个连续完整 GND 参考层，信号层紧邻地平面，电源层与地层紧耦合，避免双电源层相邻，优先选用嘉立创/天博标准对称叠层。",
        "auto_check_ids": ["PCB-P0-05"],
        "supplement_text": (
            "【由 TurboPCB 叠层与阻抗规范补齐（原 PDF 第 49 篇源站为空白页，融合第 56 篇叠层检查建议与 core/stackup_engine.py）】\n"
            "1、TurboPCB 通用硬件支持 1/2/4/6 层标准 FR4 叠层（如 4 层推荐 JLC04161H-7628：L1 Signal+Comp / L2 完整 GND / L3 Power+Signal / L4 Signal+GND；6 层推荐 JLC06161H-3313：L1/L3/L4/L6 信号，L2 完整 GND，L5 Power/GND）。\n"
            "2、4 层及以上单板必须在 L2（紧邻元件面）配置连续无割裂的完整 GND 参考平面，缩短高频回流路径并屏蔽开关噪声。\n"
            "3、叠层结构应尽量保持铜厚与介质对称防翘曲；电源层与地层相邻紧耦合以形成平面去耦电容；避免两个信号层直接相邻（若相邻须正交走线）；避免两个电源层相邻。\n"
            "4、涉及 USB3/HDMI/MIPI/千兆网口/DDR/大功率高频 Buck 时，强制优先采用 4 层或 6 层阻抗叠层，不得降级为 2 层板。"
        ),
        "curated_dos": [
            "4 层板标准采用 Signal(L1) - 完整GND(L2) - Power/Signal(L3) - Signal(L4)，L2 在高速与功率区保持无割裂完整地平面。",
            "优先选用嘉立创/天博免费或标准阻抗叠层（如 4L-JLC7628 / 4L-JLC3313 / 6L-JLC3313），保持上下对称防板弯翘。",
        ],
        "curated_donts": [
            "严禁 4/6 层板缺失完整 GND 参考层，严禁相邻两层同时大面积铺不同电源平面。",
        ],
    },
    50: {
        "stages": ["spec", "routing"],
        "feature_tags": ["always_on", "impedance"],
        "severity": "P1",
        "summary": "常见阻抗标准：单端信号/RF/SD/Flash/DDR单端=50Ω，视频模拟=75Ω，PCIe=85Ω，USB2/3/Type-C=90Ω，HDMI/DP/LVDS/eDP/MIPI/网口/SATA/DDR差分=100Ω，CAN/RS485=120Ω（均±10%）。",
        "auto_check_ids": [],
        "supplement_text": (
            "【由 TurboPCB 叠层与阻抗规范补齐（原 PDF 第 50 篇源站为空白页，汇总全书各章阻抗指标）】\n"
            "1、单端 50Ω±10%：通用高速单端、时钟、SD/eMMC、QSPI Flash、DDR/LPDDR 单端、Wi-Fi/BT/RF 天线馈线。\n"
            "2、单端 75Ω±10%：VGA R/G/B、RCA 复合视频/分量视频/同轴 S/PDIF。\n"
            "3、差分 85Ω±10%：PCIe / MiniPCIe 高速通道（部分老平台亦采用 100Ω）。\n"
            "4、差分 90Ω±10%：USB 2.0、USB 3.0/3.1、Type-C 全部差分通道。\n"
            "5、差分 100Ω±10%：HDMI、DP1.4、LVDS、eDP、MIPI DSI/CSI、百兆/千兆以太网 MDI、SATA、光口 SFP、DDR/LPDDR 时钟与 DQS。\n"
            "6、差分 120Ω±10%：CAN 总线、RS-485 工业差分总线（需配 120Ω 端接电阻）。"
        ),
        "curated_dos": [
            "在叠层冻结与布线规则(Netclass)设置阶段，严格按接口类型绑定对应目标阻抗（50Ω/75Ω/85Ω/90Ω/100Ω/120Ω ±10%）。",
        ],
        "curated_donts": [
            "严禁把 90Ω USB 差分和 100Ω HDMI/MIPI 差分混用同一随意线宽线距而不核对叠层模型。",
        ],
    },
    51: {
        "stages": ["spec", "routing"],
        "feature_tags": ["impedance"],
        "severity": "P1",
        "summary": "阻抗计算依据叠层介质厚度 H、介电常数 Er(FR4≈4.2~4.5)、成品铜厚 T 与阻焊覆盖，优先以板厂官方阻抗工具实算线宽线距并在制板说明备注阻抗层与线宽。",
        "auto_check_ids": [],
        "supplement_text": (
            "【由 TurboPCB 叠层与阻抗规范补齐（原 PDF 第 51 篇源站为空白页）】\n"
            "1、微带线（外层）与带状线（内层）阻抗核心影响参数：走线宽度 W（越宽阻抗越低）、差分间距 S（越小耦合越强阻抗越低）、参考介质厚 H（越厚阻抗越高）、介电常数 Er 与绿油厚度。\n"
            "2、在 TurboPCB 中直接调用 `preview_stackup` / `core.stackup_engine.get_stackup_template()` 获取经过嘉立创/天博实测校核的 50Ω/90Ω/100Ω 线宽线距模板。\n"
            "3、出 Gerber 时须在制板说明标注叠层代号与受控阻抗线宽/层号，允许板厂在 ±10% 内微调线宽保证实测阻抗达标。"
        ),
        "curated_dos": [
            "通过 `preview_stackup` 选取嘉立创/天博标准叠层并直接套用其校核过的 50Ω/90Ω/100Ω 线宽线距参数。",
        ],
        "curated_donts": [
            "严禁修改板厚或层数后不重新核算受控阻抗线宽。",
        ],
    },
    52: {
        "stages": ["spec"],
        "feature_tags": ["impedance"],
        "severity": "P1",
        "summary": "常用阻抗计算工具包括 Polar SI9000、嘉立创在线阻抗计算神器、华秋 DFM 阻抗工具及 KiCad 传输线计算器；工程量产须以实际打样板厂压合参数为准。",
        "auto_check_ids": [],
        "supplement_text": (
            "【由 TurboPCB 叠层与阻抗规范补齐（原 PDF 第 52 篇源站为空白页）】\n"
            "1、行业标准仿真工具：Polar SI9000（板厂压合实算基准）。\n"
            "2、免费工程工具：嘉立创阻抗计算神器（与 JLC04161H-7628/3313 等标准压合结构一一对应）、华秋 DFM 阻抗计算器、KiCad PCB Calculator。\n"
            "3、TurboPCB 内置 `core/stackup_engine.py` 已预置常用 1~6 层嘉立创/天博阻抗线宽模板，可直接用于设计约束。"
        ),
        "curated_dos": [
            "打样前核对板厂叠层代码（如 JLC04161H-7628）与实际设置的阻抗线宽线距一致。",
        ],
        "curated_donts": [
            "严禁拿不同板厂/不同半固化片(7628 vs 3313)的阻抗线宽直接套用。",
        ],
    },
    # 九、ESD/EMI 防护设计及检查 (53~57)
    53: {
        "stages": ["spec", "schematic"],
        "feature_tags": ["always_on"],
        "severity": "P1",
        "summary": "防护设计前置到原理图与结构规划阶段，同步考虑 ESD 静电泄放路径、浪涌分级防护与 EMI 辐射/传导抑制，避免后期打板整改。",
        "auto_check_ids": [],
        "curated_dos": [
            "方案冻结阶段即规划所有外露接口的 ESD/浪涌防护器件、滤波元件与接地泄放路径。",
        ],
        "curated_donts": [
            "严禁忽略外露按键、接口与金属外壳的 ESD 防护预留。",
        ],
    },
    54: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "ESD 防护铁律：核心芯片放板中部远离板边，ESD/TVS 紧靠外露接口/按键且置于信号链最前端，走线短粗表层直穿无残桩，ESD 地脚就近多地孔直连地层。",
        "auto_check_ids": ["R06", "R07", "R16", "PCB-P1-06"],
        "curated_dos": [
            "MCU/SoC 等核心芯片尽量居中布局远离板边易受静电区域；外露接口与按键全部就近配置 ESD/TVS 器件。",
            "ESD 必须排在「接口 → ESD → 滤波/阻容 → 主芯片」最前端，信号线直接穿过 ESD 焊盘不留 Stub，接地脚就近打 ≥ 2 个地孔。",
        ],
        "curated_donts": [
            "严禁把 ESD 放在主芯片侧而非接口侧，严禁接口未经过 ESD 直接分支到内部敏感芯片。",
        ],
    },
    55: {
        "stages": ["schematic", "placement", "routing"],
        "feature_tags": ["always_on"],
        "severity": "P1",
        "summary": "EMI 防护围绕“源-耦合路径-敏感体”三要素，综合运用滤波(高阻负载用电容/磁珠、低阻负载用电感/共模电感)、完整地屏蔽、阻抗控制与端接阻尼。",
        "auto_check_ids": ["R12", "PCB-P0-05"],
        "curated_dos": [
            "按负载阻抗合理选型 EMI 滤波器（高阻单端信号优先 RC/磁珠滤波，低阻电源与差分口用共模电感/Π型滤波）。",
            "强干扰源（DC-DC、高速时钟、RF）采用就近退耦、端接阻尼电阻、屏蔽罩或完整地层隔离。",
        ],
        "curated_donts": [
            "严禁把滤波器件放得远离噪声源或接口导致高频噪声提前辐射耦合。",
        ],
    },
    56: {
        "stages": ["placement", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "EMC 布局检查清单：模数/电源/保护分区无立体叠加、接口防护按严格顺序、晶振距板边/接口远且近 IC、每电源脚 0.1uF + 模块 10uF 紧贴摆放、多层板必配完整地平面。",
        "auto_check_ids": ["R03", "PCB-P0-05", "PCB-P1-06", "PCB-P1-07"],
        "curated_dos": [
            "电源口保护顺序：压敏/保险丝 → TVS → EMI滤波/共模电感；信号口顺序：ESD/TVS → 隔离变压器 → 共模电感 → 电容 → 电阻。",
            "每个 IC 电源引脚就近放 0.1uF 退耦电容（小容值更靠近引脚），模块配 10uF 储能电容；开关电源远离模拟/时钟/ADC。",
            "4 层以上单板至少 1 个完整连续 GND 平面，电源与地平面紧邻，外层空白区域铺地并打缝合地孔。",
        ],
        "curated_donts": [
            "严禁模拟、数字、开关电源在正反面上下重叠投影布置，严禁缺失 IC 就近 0.1uF 退耦电容。",
        ],
    },
    57: {
        "stages": ["routing", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "EMC 布线检查清单：关键线禁跨分割/禁 U 型 O 型/禁 Stub、晶振与开关电源电感下方全层禁走线、TVS 走线短粗 ≥10mil、电源层按 20H 内缩、保护地与信号地 ≥80mil、高压按爬电间距。",
        "auto_check_ids": ["PCB-P0-03", "PCB-P0-06", "PCB-P1-06"],
        "curated_dos": [
            "关键信号线禁止跨平面分割、避免 U/O 型回环与 Stub；晶振及开关电源电感/芯片正下方禁止走敏感信号线。",
            "浪涌/TVS 走线尽量表层短且粗（≥10mil），接口线先过保护/滤波再入芯片；变压器/光耦原副边地严格分开。",
            "保护地与信号地间距 ≥ 80mil，DC48V 爬电 ≥ 80mil，AC220V 爬电 ≥ 300mil；电源层相对地层 20H 内缩（地内缩 20mil、电源内缩 60mil）并每 150mil 打缝合地孔。",
        ],
        "curated_donts": [
            "严禁在晶振或开关电源主电感下方穿越信号线，严禁高压/AC 回路违反爬电间距红线。",
        ],
    },
    # 十、DFM 可制造分析检查 (58~60)
    58: {
        "stages": ["spec", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P1",
        "summary": "DFM 并行工程理念：将 PCB 制版与 PCBA 贴片工艺能力前置融入设计环节，减少反复改板打样、提升一次直通率与量产良率。",
        "auto_check_ids": [],
        "curated_dos": [
            "设计评审与签核阶段同步执行制版工艺边界与 SMT 组装可焊性检查，避免仅靠电气 DRC 放行。",
        ],
        "curated_donts": [
            "严禁在未核对板厂最小线宽/孔径/阻焊桥/贴片间距能力时直接发板量产。",
        ],
    },
    59: {
        "stages": ["routing", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "PCB 制版检查红线：0 开短路、禁锐角“酸角”、线宽线距满足厂能、过孔 ≥0.2mm(0.3mm最佳)、孔间距合规、引脚阻焊桥绿油 ≥4mil(焊盘间距 ≥6mil)、防阻焊少开窗、特殊方孔/半孔须备注。",
        "auto_check_ids": ["PCB-P0-01", "PCB-P0-02", "PCB-P0-03", "PCB-P0-06", "PCB-P1-04"],
        "curated_dos": [
            "签核前必查开短路、孤立铜皮、锐角酸角、线宽/线距底线、最小过孔孔径（推荐 ≥ 0.2~0.3mm）与孔到孔间距（防断钻/CAF）。",
            "密脚 IC 保证绿油阻焊桥 ≥ 4mil（焊盘间距 ≥ 6mil），核对封装阻焊开窗完整防油墨盖焊盘，金属半孔/槽孔在制板说明明确标注。",
        ],
        "curated_donts": [
            "严禁存在短路/断路未连飞线、锐角酸角、极小过孔/破孔环或焊盘阻焊漏开窗即放行打样。",
        ],
    },
    60: {
        "stages": ["placement", "dfm"],
        "feature_tags": ["always_on"],
        "severity": "P0",
        "summary": "PCBA 组装检查红线：元器件无干涉且留可焊间距、器件距板边 >5mm 或加工艺边、THT 通孔必为 PTH 金属化孔、Chip 焊盘对称防立碑、整板设计 ≥3 个非对称光学 Mark 基准点。",
        "auto_check_ids": ["PCB-P0-04", "PCB-P1-01", "PCB-P1-02"],
        "curated_dos": [
            "核查所有器件外形与焊盘间距无机械干涉，器件距板边 > 5mm（或加 5mm 工艺边），避免铣边/导轨撞坏边沿焊盘与器件。",
            "插件引脚孔属性必须为 PTH（金属化孔），核对 Chip 封装焊盘对称防立碑；批量贴片板放置 ≥ 3 个非对称分布 Mark 光学基准点（防反贴）。",
        ],
        "curated_donts": [
            "严禁器件实体重叠/越出板框，严禁把电气插件引脚误设为 NPTH 非金属孔导致开路。",
        ],
    },
}


# 机读数值工程参数表（直接供 stackup_engine / pcb_spec_auditor / 布局布线引擎读取）
PARAMETRIC_RULES: Dict[str, Any] = {
    "version": 1,
    "source": "docs/设计规范.pdf (60 篇全量企业 PCB 设计规范)",
    "copper_current_width_mil_per_amp": {
        "temp_rise_c": 10,
        "0.5oz": 40.0,
        "1oz": 20.0,
        "2oz": 10.0,
    },
    "trace_width_mil": {
        "p0_fab_hard_min": 3.0,
        "std_1oz_min": 4.0,
        "std_2oz_min": 6.0,
        "two_layer_recommended": 8.0,
        "bga_local_min": 3.5,
        "analog_recommended": 15.0,
        "analog_min": 8.0,
        "tvs_surge_min": 10.0,
    },
    "clearance_mil": {
        "p0_fab_hard_min": 3.0,
        "std_1oz_min": 4.0,
        "std_2oz_min": 6.0,
        "trace_to_board_edge_recommended": 40.0,
        "trace_to_board_edge_p1_warn": 12.0,
        "trace_to_board_edge_p0_hard": 6.0,
        "trace_to_mount_hole_mm": 1.0,
        "power_to_power_min": 10.0,
        "power_retract_from_gnd_min": 10.0,
        "gnd_retract_from_edge": 20.0,
        "power_retract_20h": 60.0,
        "pgnd_to_sgnd_min": 80.0,
        "analog_digital_split_min": 20.0,
        "solder_mask_bridge_green_mil": 4.0,
        "solder_mask_bridge_black_mil": 5.0,
    },
    "via_rules": {
        "p0_min_drill_mm": 0.15,
        "p1_recommended_min_drill_mm": 0.20,
        "optimal_drill_mm": 0.30,
        "p0_min_annular_ring_mm": 0.075,
        "recommended_annular_ring_mm": 0.125,
        "max_via_types_recommended": 3,
        "standard_via_sizes_mil": ["8/16", "10/22", "12/24"],
        "shield_via_pitch_clock_mil": 250,
        "shield_via_pitch_hdmi_mil": 150,
        "edge_stitch_via_pitch_mil": 150,
    },
    "impedance_targets_ohm": {
        "single_ended_default": 50,
        "rf_antenna": 50,
        "video_analog": 75,
        "pcie": 85,
        "usb": 90,
        "type_c": 90,
        "hdmi": 100,
        "dp": 100,
        "lvds": 100,
        "edp": 100,
        "mipi": 100,
        "ethernet": 100,
        "sata": 100,
        "optical": 100,
        "ddr_se": 50,
        "ddr_diff": 100,
        "rs485_can": 120,
        "tolerance_pct": 10,
    },
    "length_match_mil": {
        "diff_intra_default": 5,
        "usb_intra": 5,
        "type_c_intra": TYPE_C_INTRA_MIL,
        "hdmi_intra": 5,
        "dp_intra": 5,
        "mipi_intra": 5,
        "mipi_inter": 25,
        "lvds_inter": 50,
        "ethernet_intra": 5,
        "ethernet_inter": 50,
        "sd_cmd_data": 50,
        "ddr_dq_dqs": 20,
        "ddr_addr_clk": 50,
    },
    "placement_keepout_mm": {
        "comp_to_edge_recommended": 5.0,
        "comp_to_edge_p1_warn": 1.5,
        "comp_off_board_p0_tol": 0.5,
        "crystal_to_edge_recommended": 10.0,
        "crystal_to_edge_p1_warn": 4.0,
        "crystal_to_power_inductor_p1_warn": 5.0,
        "connector_keepout_same_side": 1.5,
        "connector_keepout_back": 2.5,
        "pressfit_tall_keepout": 3.0,
        "bga_same_side_keepout": 5.0,
        "bga_compact_keepout": 3.0,
        "high_to_low_freq_min": 3.0,
        "esd_to_connector_p1_max": 20.0,
        "chassis_to_digital_gnd_iso": 2.0,
    },
    "creepage_mil": {
        "dc48v_min": 80,
        "ac220v_min": 300,
    },
    "dfm_assembly": {
        "min_fiducial_marks": 3,
        "preferred_orientations_deg": [0, 90, 180, 270],
        "max_polar_orientations": 2,
    },
}


def _clean_page_text(raw: str) -> str:
    """清理 PDF 页眉页脚、多余空行与中文断行粘连。"""
    txt = re.sub(r"第\s*\d+\s*页\s*/\s*共\s*\d+\s*页", "", raw or "")
    lines = [ln.strip() for ln in txt.splitlines()]
    merged: List[str] = []
    for ln in lines:
        if not ln:
            continue
        # 跳过纯图注短行（保留正文句）
        if re.match(r"^图\s*[\d\-]+\s+[^\n]{0,40}$", ln):
            continue
        if (
            merged
            and not re.match(r"^(\d+[、\.）\)]|（\d+）|[①-⑩]|[一二三四五六七八九十]+[、\.])", ln)
            and not merged[-1].endswith(("。", "；", "：", ":", "？", "！", "!", "?"))
            and len(merged[-1]) > 18
        ):
            # 合并 PDF 硬折行
            sep = " " if (merged[-1][-1].isascii() and ln[0].isascii()) else ""
            merged[-1] = merged[-1] + sep + ln
        else:
            merged.append(ln)
    return "\n".join(merged).strip()


def _extract_pdf_rule_points(cleaned_text: str, max_points: int = 8) -> Tuple[List[str], List[str]]:
    """从清洗后的章节正文中提炼高密度规范条款（区分正向要求与明确禁忌）。"""
    dos: List[str] = []
    donts: List[str] = []
    seen: set[str] = set()

    for ln in cleaned_text.splitlines():
        s = ln.strip()
        if len(s) < 16:
            continue
        # 去掉纯介绍/目录型标题行
        if re.match(r"^\d{2}\s+", s) and len(s) < 35:
            continue
        if any(skip in s for skip in ("原网站该篇为空白页", "下载对应的DCDC", "白皮书", "是一种用于", "的简称", "的概述")):
            continue
        # 仅保留带工程指导动词或数值边界的条款
        has_action = bool(
            re.search(
                r"(必须|严禁|禁止|不得|避免|建议|尽量|优先|保持|控制|靠近|远离|包地|等长|阻抗|挖空|隔离|过孔|线宽|线距|参考|铺铜|单点|mil|mm|ohm|Ω|%|Gbps|MHz)",
                s,
                re.I,
            )
        )
        if not has_action:
            continue
        # 去掉前缀序号与多余“如图所示”尾巴
        s_clean = re.sub(r"^(\d+[、\.）\)]|（\d+）|[①-⑩])\s*", "", s)
        s_clean = re.sub(r"[，,]?\s*如[上下]?图[\d\-a-zA-Z（）\(\) ]*所示[。；]?", "。", s_clean)
        s_clean = re.sub(r"\s+", " ", s_clean).strip(" ；;，,")
        if len(s_clean) > 160:
            s_clean = s_clean[:157].rstrip("，,、 ") + "..."
        norm_key = re.sub(r"\W+", "", s_clean)[:32]
        if not norm_key or norm_key in seen:
            continue
        seen.add(norm_key)
        if any(neg in s_clean for neg in ("严禁", "禁止", "不得", "不允许", "不可", "不要")):
            if len(donts) < max_points // 2 + 1:
                donts.append(s_clean)
        else:
            if len(dos) < max_points:
                dos.append(s_clean)
    return dos, donts


def compile_knowledge_base(pdf_path: str = DEFAULT_PDF_PATH, out_dir: str = KB_DIR) -> Dict[str, Any]:
    if not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"未找到设计规范 PDF：{pdf_path}")

    os.makedirs(out_dir, exist_ok=True)
    doc = fitz.open(pdf_path)
    toc = doc.get_toc()

    # 提取全部 60 篇二级章节
    l1 = ""
    raw_chapters: List[Dict[str, Any]] = []
    for lvl, title, page in toc:
        if lvl == 1:
            l1 = title.strip()
        elif lvl == 2:
            raw_chapters.append({"section": l1, "title": re.sub(r"\s+", " ", title.strip()), "start_page": int(page)})

    if len(raw_chapters) != 60:
        print(f"[WARN] Expected 60 chapters, got {len(raw_chapters)}")

    chapters_out: List[Dict[str, Any]] = []
    rule_cards_out: List[Dict[str, Any]] = []
    pages_rows: List[Tuple[int, int, str, str, int]] = []

    for idx, ch in enumerate(raw_chapters, 1):
        start_p = ch["start_page"]
        end_p = (raw_chapters[idx]["start_page"] - 1) if idx < len(raw_chapters) else len(doc)
        if end_p < start_p:
            end_p = start_p

        meta = CHAPTER_META.get(idx, {
            "stages": ["placement", "routing"],
            "feature_tags": ["always_on"],
            "severity": "P1",
            "summary": ch["title"],
            "auto_check_ids": [],
            "curated_dos": [],
            "curated_donts": [],
        })

        page_texts: List[str] = []
        pages_with_diagrams: List[int] = []
        total_imgs = 0
        for pno in range(start_p, end_p + 1):
            page_obj = doc[pno - 1]
            cleaned = _clean_page_text(page_obj.get_text())
            n_img = len(page_obj.get_images())
            total_imgs += n_img
            if n_img > 0:
                pages_with_diagrams.append(pno)
            page_texts.append(cleaned)
            pages_rows.append((pno, idx, ch["title"], cleaned, n_img))

        full_text = "\n\n".join(t for t in page_texts if t).strip()
        is_supplemented = False
        if "supplement_text" in meta and (len(full_text) < 160 or "空白页" in full_text):
            full_text = str(meta["supplement_text"]).strip()
            is_supplemented = True

        # 合并精选规则与 PDF 原文提炼规则（去重，保证每章均有高纯度干货）
        pdf_dos, pdf_donts = _extract_pdf_rule_points(full_text, max_points=6)
        curated_dos = list(meta.get("curated_dos") or [])
        curated_donts = list(meta.get("curated_donts") or [])

        def _merge_unique(primary: List[str], secondary: List[str], limit: int) -> List[str]:
            res = list(primary)
            seen_k = {re.sub(r"\W+", "", x)[:20] for x in res}
            for item in secondary:
                k = re.sub(r"\W+", "", item)[:20]
                if k and k not in seen_k:
                    res.append(item)
                    seen_k.add(k)
                if len(res) >= limit:
                    break
            return res[:limit]

        final_dos = _merge_unique(curated_dos, pdf_dos, limit=6)
        final_donts = _merge_unique(curated_donts, pdf_donts, limit=3)

        code = f"CH{idx:02d}"
        card_id = f"SPEC-{code}"

        ch_rec = {
            "chapter_no": idx,
            "code": code,
            "section": ch["section"],
            "title": ch["title"],
            "start_page": start_p,
            "end_page": end_p,
            "diagram_count": total_imgs,
            "pages_with_diagrams": pages_with_diagrams,
            "stages": list(meta["stages"]),
            "feature_tags": list(meta["feature_tags"]),
            "severity": str(meta["severity"]),
            "is_supplemented": is_supplemented,
            "char_count": len(full_text),
            "cleaned_text": full_text,
        }
        chapters_out.append(ch_rec)

        check_items: List[str] = []
        if final_dos:
            check_items.append(final_dos[0])
        if len(final_dos) > 1:
            check_items.append(final_dos[1])
        if final_donts:
            check_items.append(final_donts[0])

        card_rec = {
            "id": card_id,
            "chapter_no": idx,
            "code": code,
            "section": ch["section"],
            "title": ch["title"],
            "stages": list(meta["stages"]),
            "feature_tags": list(meta["feature_tags"]),
            "severity": str(meta["severity"]),
            "pdf_pages": [start_p, end_p],
            "diagram_count": total_imgs,
            "has_diagram": total_imgs > 0,
            "pages_with_diagrams": pages_with_diagrams,
            "summary": str(meta["summary"]),
            "dos": final_dos,
            "donts": final_donts,
            "check_items": check_items,
            "auto_check_ids": list(meta.get("auto_check_ids") or []),
            "is_supplemented": is_supplemented,
            "source": "enterprise_design_spec_pdf",
            "enabled": True,
        }
        rule_cards_out.append(card_rec)

    compiled_at = time.strftime("%Y-%m-%d %H:%M:%S")
    pdf_meta = {
        "source_pdf": "docs/设计规范.pdf",
        "total_pages": len(doc),
        "total_chapters": len(chapters_out),
        "total_rule_cards": len(rule_cards_out),
        "total_diagrams": sum(c["diagram_count"] for c in chapters_out),
        "supplemented_chapters": [c["code"] for c in chapters_out if c["is_supplemented"]],
        "compiled_at": compiled_at,
    }

    # 1. chapters.json
    with open(os.path.join(out_dir, "chapters.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": pdf_meta, "chapters": chapters_out}, f, ensure_ascii=False, indent=2)

    # 2. rule_cards.json
    with open(os.path.join(out_dir, "rule_cards.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": pdf_meta, "cards": rule_cards_out}, f, ensure_ascii=False, indent=2)

    # 3. parametric_rules.json
    param_out = dict(PARAMETRIC_RULES)
    param_out["compiled_at"] = compiled_at
    with open(os.path.join(out_dir, "parametric_rules.json"), "w", encoding="utf-8") as f:
        json.dump(param_out, f, ensure_ascii=False, indent=2)

    # 4. spec_index.sqlite
    db_path = os.path.join(out_dir, "spec_index.sqlite")
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.executescript(
            """
            CREATE TABLE chapters (
                chapter_no INTEGER PRIMARY KEY,
                code TEXT NOT NULL,
                section TEXT NOT NULL,
                title TEXT NOT NULL,
                start_page INTEGER NOT NULL,
                end_page INTEGER NOT NULL,
                diagram_count INTEGER NOT NULL,
                pages_with_diagrams TEXT NOT NULL,
                stages TEXT NOT NULL,
                feature_tags TEXT NOT NULL,
                severity TEXT NOT NULL,
                is_supplemented INTEGER NOT NULL,
                cleaned_text TEXT NOT NULL
            );
            CREATE TABLE pages (
                page_no INTEGER PRIMARY KEY,
                chapter_no INTEGER NOT NULL,
                chapter_title TEXT NOT NULL,
                page_text TEXT NOT NULL,
                diagram_count INTEGER NOT NULL
            );
            CREATE TABLE cards (
                id TEXT PRIMARY KEY,
                chapter_no INTEGER NOT NULL,
                title TEXT NOT NULL,
                section TEXT NOT NULL,
                stages TEXT NOT NULL,
                feature_tags TEXT NOT NULL,
                severity TEXT NOT NULL,
                summary TEXT NOT NULL,
                body_text TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE chapters_fts USING fts5(
                code, section, title, feature_tags, cleaned_text,
                tokenize='unicode61'
            );
            """
        )
        for c in chapters_out:
            cur.execute(
                """INSERT INTO chapters VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    c["chapter_no"],
                    c["code"],
                    c["section"],
                    c["title"],
                    c["start_page"],
                    c["end_page"],
                    c["diagram_count"],
                    json.dumps(c["pages_with_diagrams"]),
                    json.dumps(c["stages"]),
                    json.dumps(c["feature_tags"]),
                    c["severity"],
                    1 if c["is_supplemented"] else 0,
                    c["cleaned_text"],
                ),
            )
            cur.execute(
                """INSERT INTO chapters_fts VALUES (?,?,?,?,?)""",
                (c["code"], c["section"], c["title"], " ".join(c["feature_tags"]), c["cleaned_text"]),
            )
        for row in pages_rows:
            cur.execute("""INSERT OR REPLACE INTO pages VALUES (?,?,?,?,?)""", row)
        for card in rule_cards_out:
            body_text = "\n".join([card["summary"]] + card["dos"] + card["donts"])
            cur.execute(
                """INSERT INTO cards VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    card["id"],
                    card["chapter_no"],
                    card["title"],
                    card["section"],
                    json.dumps(card["stages"]),
                    json.dumps(card["feature_tags"]),
                    card["severity"],
                    card["summary"],
                    body_text,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    doc.close()
    return pdf_meta


if __name__ == "__main__":
    summary = compile_knowledge_base()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
