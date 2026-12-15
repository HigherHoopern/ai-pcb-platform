#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 定制版维吉尔 (Virgil Custom Edition) 独立引擎包

完全独立于现有标准版 (standard) 与专业版 (pro) 链路：
  - 默认全工位模型统一为 `gpt-6.2-astra`（自动兼容 `gemini-4-neo` 别名），预留按工位混排扩展位
  - 6 道原理图一次成功率硬防线：防线0四段式规格冻结 + 防线1 PinMap 抽取 + 防线2 15 个黄金积木 + 防线3 10 条确定性电气语义审计 + 防线4 独立 Critic + 防线5 官方 ERC 锁图
  - 受控 `pi` CLI 专业工位：PCB 残余精修 + 嵌入式 C 语言驱动编译排错，配合独立裁判闭环
  - 100% 继承维吉尔互动式开发体验（SSE 流式轨迹 + HITL 审批卡片 + 双 EDA 引擎切换）
"""

from core.virgil_custom.config import (
    DEFAULT_CUSTOM_MODEL,
    get_custom_virgil_status,
    normalize_custom_model_name,
    resolve_custom_role_llm_config,
)
from core.virgil_custom.engineering_lessons import (
    format_lessons_for_prompt,
    load_engineering_lessons,
    record_engineering_lesson,
)

__all__ = [
    "DEFAULT_CUSTOM_MODEL",
    "get_custom_virgil_status",
    "normalize_custom_model_name",
    "resolve_custom_role_llm_config",
    "load_engineering_lessons",
    "record_engineering_lesson",
    "format_lessons_for_prompt",
]
