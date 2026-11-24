#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI-PCB Platform 智能需求提炼器 (Agent Requirement Distiller)

驱动引擎：SiliconFlow DeepSeek-V4-Flash
核心流程：
  1. 调用 doc_parser 深度解析 Excel (.xlsx/.xls), Word (.docx/.doc), PDF, Markdown 需求附件；
  2. 调用 DeepSeek-V4-Flash 大模型提炼硬件尺寸、电源架构、MCU选型、外设清单及引脚映射表 (Pinout Table)；
  3. 格式化为标准结构化对象，返回给前端或 CLI 等待用户确认 (Gate 1 评审门禁)。
"""

import sys, os, re, json
PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PLATFORM_ROOT)

from core.doc_parser import parse_document
from core.llm_client import call_llm
from core.config_manager import resolve_llm_config

SYSTEM_PROMPT = """你是一位精通工业级硬件与嵌入式 C 系统的首席架构师 AI。
你的任务是从用户上传的电路板需求描述、引脚定义表格或机械尺寸图纸中，深度提炼并规范化出完整的【硬件与嵌入式工程需求模型】。

请输出且仅输出合法的 JSON 对象，格式如下：
{
  "project_name": "项目英文或缩写名称 (如: Smart-Env-Controller)",
  "project_summary": "100字以内的项目功能概括",
  "mechanical": {
    "width_mm": 50.0,
    "height_mm": 30.0,
    "thickness_mm": 1.0,
    "layers": 2,
    "fillet_mm": 1.0,
    "mounting_holes": "安装孔/定位孔描述",
    "height_limits": "元器件限高描述",
    "keepouts": "禁布区描述"
  },
  "power": {
    "input_source": "供电类型与电压 (如: 1.5V干电池 / 3.7V锂电 / USB 5V)",
    "operating_voltage": "系统主工作电压 (如: 3.3V)",
    "boost_or_buck": "升降压拓扑要求",
    "max_current": "最大负载电流",
    "low_power_spec": "低功耗指标 (如休眠 < 10uA)",
    "protection": ["防反接保护", "ESD/TVS静电防护"]
  },
  "mcu": {
    "model": "推荐或指定的MCU型号 (如: STM32L011F4U6TR / ESP32-S3)",
    "package": "封装 (如: QFN-20 / LQFP-48)",
    "debug_interface": "SWD / JTAG / UART",
    "firmware_framework": "纯嵌入式 C (裸机/CMSIS) / FreeRTOS"
  },
  "peripherals": ["外设1", "外设2", "外设3"],
  "pinout_table": [
    {
      "pin": "MCU引脚 (如 PA0)",
      "net_name": "网络标号 (如 LDR_ADC)",
      "function": "复用功能 (如 ADC_IN0)",
      "description": "功能与连接描述"
    }
  ],
  "manufacturing": {
    "fab": "JLCPCB (嘉立创)",
    "finish": "ENIG (沉金)",
    "faraday_cage": true,
    "acid_trap_chamfer": true
  }
}
务必保证输出的 JSON 语法完全合法，严禁输出任何额外的解释文本。"""

def _heuristic_extract_spec_from_text(combined_content: str, processed_files: list) -> dict:
    """当大模型暂不可用时，基于确定性规则从 PDF/Excel/Word/Markdown 正文中提取核心工程与主控参数"""
    from core.mcu_database import match_mcu_profile, get_mcu_default_pinout

    text = combined_content or ""
    # 1. 工程名称：优先从标题或首个文件名推断
    proj_name = ""
    m_name = re.search(r"(?:项目名称|工程名称|产品名称|Project\s*Name)\s*[:：]\s*([^\n\r,，;；]{2,48})", text, re.I)
    if m_name:
        proj_name = m_name.group(1).strip().strip("《》\"'[]【】")
    if not proj_name and processed_files:
        stem = os.path.splitext(os.path.basename(processed_files[0]))[0]
        proj_name = re.sub(r"[\s]+", "-", stem).strip("-_") or "Hardware-Project"
    if not proj_name:
        proj_name = "Hardware-Project"

    # 2. 主控芯片型号识别
    mcu_patterns = [
        r"\b(STM32[A-Z0-9]{4,14})\b",
        r"\b(ESP32(?:-[SCCH][0-9A-Z-]+)?)\b",
        r"\b(GD32[A-Z0-9]{4,14})\b",
        r"\b(CH32V[0-9A-Z]{3,10})\b",
        r"\b(NRF52[0-9A-Z]{3,8})\b",
        r"\b(RP2040|RP2350)\b",
        r"\b(ATMEGA[0-9A-Z]+|MSP430[A-Z0-9]+|LPC[0-9A-Z]+)\b",
    ]
    mcu_model = "STM32G030F6P6"
    for pat in mcu_patterns:
        mm = re.search(pat, text, re.I)
        if mm:
            mcu_model = mm.group(1).upper()
            break
    prof = match_mcu_profile(mcu_model)

    m_pkg = re.search(r"\b((?:LQFP|QFN|TSSOP|TQFP|BGA|WLCSP|SOP|SSOP|QFP|SOIC)-?\d{1,3})\b", text, re.I)
    mcu_pkg = m_pkg.group(1).upper() if m_pkg else prof.get("package", "TSSOP-20")

    # 3. 机械板框尺寸与层数
    width_mm, height_mm, thickness_mm, layers = 60.0, 40.0, 1.6, 2
    m_dim = re.search(r"(\d{2,3}(?:\.\d+)?)\s*(?:mm)?\s*[×xX\*]\s*(\d{2,3}(?:\.\d+)?)\s*mm", text, re.I)
    if not m_dim:
        m_dim = re.search(r"(?:尺寸|板框|外形|大小)[^\n\r]{0,16}?(\d{2,3}(?:\.\d+)?)\s*[×xX\*]\s*(\d{2,3}(?:\.\d+)?)", text, re.I)
    if m_dim:
        w_v, h_v = float(m_dim.group(1)), float(m_dim.group(2))
        if 10 <= w_v <= 500 and 10 <= h_v <= 500:
            width_mm, height_mm = w_v, h_v

    m_th = re.search(r"(?:板厚|厚度)\s*[:：]?\s*(\d(?:\.\d)?)\s*mm", text, re.I)
    if m_th:
        thickness_mm = float(m_th.group(1))

    m_lay = re.search(r"([2468])\s*(?:层板|层|layers?)", text, re.I)
    if m_lay:
        layers = int(m_lay.group(1))

    # 4. 供电方式
    power_source = "USB Type-C 5V"
    for p_pat, p_label in [
        (r"24\s*V", "DC 24V 工业供电"),
        (r"12\s*V", "DC 12V 供电"),
        (r"Type-?C|USB\s*5V|USB-C", "USB Type-C 5V"),
        (r"3\.7\s*V|锂电|Li-?Po|18650", "3.7V 锂电池"),
        (r"1\.5\s*V|干电池|AA|AAA", "1.5V 干电池"),
        (r"5\s*V", "DC 5V 供电"),
    ]:
        if re.search(p_pat, text, re.I):
            power_source = p_label
            break

    # 5. 常见外设关键词
    periph_catalog = [
        ("OLED", "OLED 显示屏"), ("LCD", "LCD 屏幕"), ("SHT30", "SHT30 温湿度传感器"),
        ("SHT40", "SHT40 温湿度传感器"), ("BME280", "BME280 气压温湿度传感器"),
        ("MPU6050", "MPU6050 陀螺仪"), ("IMU", "IMU 姿态传感器"), ("RS485", "RS485 通信接口"),
        ("CAN", "CAN 总线接口"), ("UART", "UART 串口"), ("SPI", "SPI 外设总线"),
        ("I2C", "I2C 传感器总线"), ("PWM", "PWM 驱动输出"), ("ADC", "ADC 模拟采集"),
        ("Wi-?Fi", "Wi-Fi 无线通信"), ("BLE|蓝牙", "BLE 蓝牙通信"), ("LoRa", "LoRa 远距通信"),
        ("继电器|Relay", "继电器控制"), ("蜂鸣器|Buzzer", "蜂鸣器告警"), ("按键|KEY|Button", "用户按键"),
        ("LED", "状态指示 LED"), ("Flash|SD卡|TF卡", "外部存储"), ("电机|Motor|FOC", "电机驱动"),
    ]
    peripherals = []
    for k_pat, k_label in periph_catalog:
        if re.search(k_pat, text, re.I) and k_label not in peripherals:
            peripherals.append(k_label)
    if not peripherals:
        peripherals = ["状态指示 LED", "用户按键", "I2C 传感器接口", "SWD 调试接口"]

    # 6. 尝试从表格/文本行中提取真实引脚映射 (如 PA0 / PB6 / GPIO4)
    pinout_table = []
    seen_pins = set()
    pin_row_re = re.compile(
        r"\b(P[A-H]\d{1,2}|GPIO\d{1,2}|GP\d{1,2})\b\s*[\|\t,，:：\s]+\s*([A-Z][A-Z0-9_]{1,24})(?:\s*[\|\t,，:：\s]+\s*([^\n\r\|]{2,40}))?"
    )
    for m in pin_row_re.finditer(text):
        p_id = m.group(1).upper()
        net = m.group(2).upper()
        desc = (m.group(3) or "").strip(" |\t,，")
        if p_id in seen_pins or net in {"PIN", "GPIO", "NC", "NONE", "MCU"}:
            continue
        seen_pins.add(p_id)
        func = "GPIO_Output"
        up_all = f"{net} {desc}".upper()
        if "SCL" in up_all:
            func = "I2C1_SCL"
        elif "SDA" in up_all:
            func = "I2C1_SDA"
        elif "TX" in up_all or "UART" in up_all:
            func = "USART_TX"
        elif "RX" in up_all:
            func = "USART_RX"
        elif "ADC" in up_all or "AIN" in up_all:
            func = "ADC_IN"
        elif "PWM" in up_all or "TIM" in up_all:
            func = "TIM_PWM"
        elif "SWDIO" in up_all:
            func = "SYS_SWDIO"
        elif "SWCLK" in up_all:
            func = "SYS_SWCLK"
        elif "KEY" in up_all or "BTN" in up_all:
            func = "GPIO_Input"
        pinout_table.append({
            "pin": p_id,
            "net_name": net,
            "function": func,
            "description": desc or f"从需求文档自动提取 ({net})",
        })
        if len(pinout_table) >= 24:
            break

    if len(pinout_table) < 2:
        pinout_table = get_mcu_default_pinout(mcu_model)

    summary_snip = f"基于 {', '.join(processed_files[:3]) or '上传资料'} 自动解析：{mcu_model} ({mcu_pkg})，{int(width_mm)}×{int(height_mm)}mm {layers}层板，{power_source}，含 {', '.join(peripherals[:4])}。"

    return {
        "project_name": proj_name,
        "project_summary": summary_snip[:160],
        "mechanical": {
            "width_mm": width_mm,
            "height_mm": height_mm,
            "thickness_mm": thickness_mm,
            "layers": layers,
            "fillet_mm": 1.5,
            "mounting_holes": "四角 M2.5 定位孔",
            "height_limits": "正面常规限高",
            "keepouts": "板边 3.0mm 工艺与屏蔽区",
        },
        "power": {
            "input_source": power_source,
            "operating_voltage": "3.3V",
            "boost_or_buck": "DC-DC / LDO 稳压至 3.3V",
            "max_current": "500mA",
            "low_power_spec": "支持低功耗休眠",
            "protection": ["防反接保护", "ESD/TVS 静电防护"],
        },
        "mcu": {
            "model": mcu_model,
            "package": mcu_pkg,
            "debug_interface": "USB/UART" if "ESP32" in mcu_model else "SWD",
            "firmware_framework": "纯嵌入式 C (裸机/状态机)",
        },
        "peripherals": peripherals,
        "pinout_table": pinout_table,
        "manufacturing": {
            "fab": "JLCPCB (嘉立创)",
            "finish": "ENIG (沉金)",
            "faraday_cage": True,
            "acid_trap_chamfer": True,
        },
    }


def distill_requirements(file_paths = None, custom_text: str = "") -> dict:
    processed_files = []
    parsed_files_meta = []
    combined_content = ""

    # 兼容单个路径或路径列表
    if file_paths:
        if isinstance(file_paths, str):
            file_paths = [file_paths]
        for idx, fp in enumerate(file_paths, start=1):
            if fp and os.path.exists(fp):
                try:
                    parsed = parse_document(fp)
                    processed_files.append(parsed["filename"])
                    txt = parsed["full_text"].strip()
                    parsed_files_meta.append({
                        "filename": parsed["filename"],
                        "file_type": parsed["file_type"],
                        "chars": len(txt),
                        "status": "ok",
                    })
                    combined_content += f"=== 需求材料 [{idx}/{len(file_paths)}]: {parsed['filename']} ({parsed['file_type'].upper()}) ===\n"
                    combined_content += txt + "\n\n"
                except Exception as ex:
                    print(f"[Warn] 解析文件 {fp} 失败: {ex}")
                    parsed_files_meta.append({
                        "filename": os.path.basename(fp),
                        "file_type": os.path.splitext(fp)[1].lstrip(".") or "unknown",
                        "chars": 0,
                        "status": f"error: {ex}",
                    })
                    combined_content += f"=== 需求材料 [{idx}]: {os.path.basename(fp)} (解析异常: {ex}) ===\n\n"

    if custom_text and custom_text.strip():
        combined_content += f"=== 用户自定义设计说明与补充要求 ===\n{custom_text.strip()}\n\n"

    if not combined_content.strip():
        raise ValueError("请至少上传一个需求文件或输入自定义需求描述！")

    source_name = ", ".join(processed_files) if processed_files else "自定义需求输入"
    source_type = f"多文件协同 ({len(processed_files)} 份材料)" if len(processed_files) > 1 else ("单文件解析" if processed_files else "TEXT")

    # 限制输入长度，避免超出上下文窗口（截取前 24000 字）
    llm_input = combined_content
    if len(llm_input) > 24000:
        llm_input = llm_input[:24000] + "\n...(后文截断)..."

    user_prompt = f"""以下是硬件与嵌入式项目的全量需求材料（已汇总 {len(processed_files)} 个附件与用户补充要求）：

{llm_input}

请综合交叉分析上述所有文档（包含机械尺寸、引脚映射、电源拓扑、器件选型与固件逻辑），提取全部关键参数与引脚定义，输出符合规范的纯 JSON 对象。"""

    llm_cfg = resolve_llm_config("req_distill")
    active_model_label = f"{llm_cfg.get('provider_name')} · {llm_cfg.get('model_name')}"
    extraction_mode = "llm"
    spec_data = None

    try:
        print(f"[*] 正在调用 {active_model_label} 交叉提炼多文档需求 ({source_name})...")
        raw_response = call_llm(user_prompt, system_prompt=SYSTEM_PROMPT, json_mode=True, temperature=llm_cfg.get("temperature", 0.1), task_type="req_distill")

        # 清洗 JSON
        clean_json_str = raw_response.strip()
        if clean_json_str.startswith("```json"):
            clean_json_str = clean_json_str[7:]
        if clean_json_str.startswith("```"):
            clean_json_str = clean_json_str[3:]
        if clean_json_str.endswith("```"):
            clean_json_str = clean_json_str[:-3]
        clean_json_str = clean_json_str.strip()

        try:
            spec_data = json.loads(clean_json_str)
        except json.JSONDecodeError as e:
            print(f"[Warn] JSON 解析失败，尝试正则抓取: {e}")
            m = re.search(r'\{.*\}', clean_json_str, re.DOTALL)
            if m:
                spec_data = json.loads(m.group(0))
            else:
                raise RuntimeError(f"无法将大模型输出解析为有效 JSON: {clean_json_str[:200]}")
    except Exception as llm_err:
        print(f"[Warn] 大模型需求提炼异常 ({llm_err})，自动启用本地多文档结构化解析兜底引擎...")
        extraction_mode = "local_parser_fallback"
        active_model_label = "本地多文档规则提取引擎 (LLM 不可用兜底)"
        spec_data = _heuristic_extract_spec_from_text(combined_content, processed_files)

    # 生成供用户审阅的人类友好 Markdown
    review_md = f"""# 📋 硬件与嵌入式需求对标确认单 (Gate 1 评审)
> **需求来源**：`{source_name}` ({source_type})  
> **提炼引擎**：`{active_model_label}`  
> **当前状态**：**⏳ 等待用户审查确认 (Pending User Confirmation)**

---

### 1. 结构与尺寸规格
* **板卡外形**：{spec_data.get('mechanical', {}).get('width_mm', 50)} × {spec_data.get('mechanical', {}).get('height_mm', 30)} mm (板厚 {spec_data.get('mechanical', {}).get('thickness_mm', 1.0)} mm)
* **叠层方案**：标准 {spec_data.get('mechanical', {}).get('layers', 2)} 层板 (双面接地铺铜)
* **倒角与避空**：四角 R{spec_data.get('mechanical', {}).get('fillet_mm', 1.0)} 倒角 | 定位孔: {spec_data.get('mechanical', {}).get('mounting_holes', '无')}
* **限高与禁布**：{spec_data.get('mechanical', {}).get('height_limits', '正面常规限高')}

### 2. 电源系统与电气防护
* **供电源**：{spec_data.get('power', {}).get('input_source', '3.7V 锂电池')}
* **升压/降压需求**：{spec_data.get('power', {}).get('boost_or_buck', 'LDO 输出 3.3V')}
* **低功耗指标**：{spec_data.get('power', {}).get('low_power_spec', '待机休眠')}
* **安全保护**：{", ".join(spec_data.get('power', {}).get('protection', ['防反接', 'ESD']))}

### 3. 主控芯片与固件框架
* **主控型号**：`{spec_data.get('mcu', {}).get('model', 'STM32')}` (封装: `{spec_data.get('mcu', {}).get('package', 'QFN')}`)
* **调试接口**：`{spec_data.get('mcu', {}).get('debug_interface', 'SWD')}`
* **开发框架**：`{spec_data.get('mcu', {}).get('firmware_framework', '纯嵌入式 C')}`

### 4. 识别到的外设列表
{chr(10).join([f"* [x] **{p}**" for p in spec_data.get('peripherals', [])])}

### 5. 软硬件协同引脚映射表 (Pinout Matrix)
| 引脚 (Pin) | 网络名称 (Net) | 复用功能 (Function) | 功能说明 (Description) |
| :--- | :--- | :--- | :--- |
"""
    for pin in spec_data.get("pinout_table", []):
        review_md += f"| `{pin.get('pin', '-')}` | **`{pin.get('net_name', '-')}`** | `{pin.get('function', '-')}` | {pin.get('description', '-')} |\n"

    # 生成供后续 Coding Agent 一键开工的 Action Plan Prompt
    mech = spec_data.get('mechanical', {})
    pwr = spec_data.get('power', {})
    mcu = spec_data.get('mcu', {})
    agent_prompt = f"""【已确认工程需求】：{spec_data.get('project_name', 'Hardware-Project')}
【功能概括】：{spec_data.get('project_summary', '')}
【机械尺寸】：{mech.get('width_mm', 50)} x {mech.get('height_mm', 30)} mm，板厚 {mech.get('thickness_mm', 1.0)}mm，{mech.get('layers', 2)}层板，四角倒角 R{mech.get('fillet_mm', 1.0)}mm。
【供电系统】：{pwr.get('input_source', '3.7V')}，拓扑：{pwr.get('boost_or_buck', 'LDO')}，保护机制：{', '.join(pwr.get('protection', []))}。
【主控芯片】：{mcu.get('model', 'STM32')} ({mcu.get('package', 'QFN')})，{mcu.get('debug_interface', 'SWD')} 调试接口。
【外设清单】：{', '.join(spec_data.get('peripherals', []))}
【引脚定义】：共分配 {len(spec_data.get('pinout_table', []))} 个功能引脚。
【工业军规】：嘉立创沉金 ENIG 标准，外沿环绕 3mm 法拉第接地屏蔽笼，死铜孤岛全面剥离，45° 钝角防酸角平滑走线。
请 Coding Agent 基于单一事实源 (SSOT) 开始设计 KiCad 原理图、PCB 布局布线及配套嵌入式 C 语言驱动代码，并执行 kicad-cli DRC 0 违规验收。"""

    return {
        "filename": source_name,
        "file_type": source_type,
        "parsed_files": parsed_files_meta,
        "extraction_mode": extraction_mode,
        "spec": spec_data,
        "pinout_table": spec_data.get("pinout_table", []),
        "review_md": review_md,
        "agent_prompt": agent_prompt,
        "status": "pending_user_confirmation"
    }

def distill_requirements_from_file(file_path: str) -> dict:
    return distill_requirements(file_path=file_path)

if __name__ == "__main__":
    if len(sys.argv) > 1:
        res = distill_requirements_from_file(sys.argv[1])
        print(res["review_md"])
