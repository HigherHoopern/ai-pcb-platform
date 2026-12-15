"""Structured embedded C/C++ compiler & linker diagnostics parser for TurboPCB.

Parses raw output from ARM-GCC (`arm-none-eabi-gcc`), GNU `ld` / `collect2`,
PlatformIO builds, and Keil MDK (`UV4` / `armcc` / `armclang`) into structured
error/warning records with file:line:col locations, Chinese root-cause
explanations, actionable embedded-C fix suggestions, and compact LLM repair
prompt snippets.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Diagnostic knowledge base (embedded C / ARM Cortex-M / GNU ld / Keil)
# ---------------------------------------------------------------------------

_MESSAGE_RULES: List[Tuple[re.Pattern[str], str, str, str, str]] = [
    # (pattern, code, category, explanation_zh, suggested_fix_zh)
    (
        re.compile(r"No such file or directory", re.IGNORECASE),
        "PREPROC_MISSING_HEADER",
        "preprocessor",
        "找不到被 #include 引用的头文件或目标源文件。",
        "检查 #include 路径大小写与相对路径；若缺少 bsp_pinout.h，先触发 SSOT 头文件同步，或检查 Makefile / platformio.ini 的 -I 搜索目录。",
    ),
    (
        re.compile(r"undeclared\s*\(first use|was not declared in this scope|identifier\s+[\"'].+?[\"']\s+is undefined", re.IGNORECASE),
        "GCC_UNDECLARED_IDENT",
        "compile",
        "引用了未声明的变量、宏或外设引脚标识符。",
        "核对 Drivers/bsp_pinout.h 中的引脚宏定义、确认已 #include 对应驱动头文件，并检查 MCU 型号宏（如 -DSTM32G030xx / -DPY32F030x8）。",
    ),
    (
        re.compile(r"unknown type name|does not name a type", re.IGNORECASE),
        "GCC_UNKNOWN_TYPE",
        "compile",
        "编译器不识别该类型名（常见于缺少 stdint/stdbool 或 CMSIS/HAL 类型头）。",
        "在文件顶部补充 #include <stdint.h>、#include <stdbool.h> 或对应的 MCU 寄存器/驱动头文件。",
    ),
    (
        re.compile(r"implicit declaration of function", re.IGNORECASE),
        "GCC_IMPLICIT_FUNC",
        "compile",
        "函数在调用前未声明原型，C99 严格模式下会触发告警或错误，且易导致返回值截断引发 HardFault。",
        "在对应 .h 头文件中声明函数原型并在调用处 #include，确保调用签名的返回类型与参数一致。",
    ),
    (
        re.compile(r"conflicting types for|declaration of .+ conflicts with", re.IGNORECASE),
        "GCC_CONFLICTING_TYPES",
        "compile",
        "函数的声明与实现（或多次声明）之间签名不一致。",
        "对比 .h 头文件声明与 .c 文件实现，统一返回类型、参数类型及 const/volatile 限定符。",
    ),
    (
        re.compile(r"redefinition of|redeclared as different kind of symbol", re.IGNORECASE),
        "GCC_REDEFINITION",
        "compile",
        "同一作用域内重复定义了结构体、函数或全局变量。",
        "检查头文件是否缺少 #ifndef/#define/#endif 保护宏；全局变量仅在一个 .c 中定义，头文件改为 extern 声明。",
    ),
    (
        re.compile(r"has no member named|request for member .+ in something not a structure", re.IGNORECASE),
        "GCC_NO_MEMBER",
        "compile",
        "访问的结构体或外设寄存器不包含该字段名（常见于跨系列 STM32/PY32/GD32 寄存器差异）。",
        "核对当前芯片系列的数据手册/头文件中对应外设寄存器结构体字段（例如 G0 与 F1 的 GPIO/RCC/TIM 字段差异）。",
    ),
    (
        re.compile(r"too (?:few|many) arguments to function", re.IGNORECASE),
        "GCC_ARG_COUNT",
        "compile",
        "函数调用传入的实参数量与函数原型定义不匹配。",
        "对照函数原型检查参数列表顺序与数量，修正调用点。",
    ),
    (
        re.compile(r"incompatible (?:pointer )?type|makes (?:integer|pointer) from (?:pointer|integer)|cannot convert", re.IGNORECASE),
        "GCC_TYPE_MISMATCH",
        "compile",
        "赋值或传参存在指针层级或数据类型不兼容。",
        "检查变量类型、取址符 & / 解引用 * 是否遗漏，并确保外设寄存器指针保留 volatile 修饰。",
    ),
    (
        re.compile(r"discards? ['\"`]?(?:volatile|const)['\"`]? qualifier", re.IGNORECASE),
        "GCC_DISCARDED_QUALIFIER",
        "compile",
        "类型转换或传参丢弃了 volatile 或 const 限定符，在嵌入式中断/寄存器访问中可能导致编译器误优化。",
        "在目标函数参数或指针声明中保留 volatile/const 限定符，不要强制去掉外设寄存器的 volatile。",
    ),
    (
        re.compile(r"expected\s+['\"`;)}\]]|expected expression|expected declaration|stray ['\"`]", re.IGNORECASE),
        "GCC_SYNTAX_ERROR",
        "compile",
        "C/C++ 语法解析失败（常见于缺少分号、括号不配对或误混入中文标点）。",
        "重点检查报错行及其上一行代码末尾的分号、括号闭合与全角字符。",
    ),
    (
        re.compile(r"lvalue required", re.IGNORECASE),
        "GCC_LVALUE_REQUIRED",
        "compile",
        "赋值或取址左侧不是可修改的左值。",
        "检查是否将条件判断 == 误写为 =，或试图修改宏常量/只读表达式。",
    ),
    (
        re.compile(r"unused (?:variable|parameter|but set variable|function)", re.IGNORECASE),
        "GCC_UNUSED_SYMBOL",
        "compile",
        "存在未使用的变量、参数或静态函数（-Wall -Wextra 告警）。",
        "清理无用变量；若为回调/中断占位参数，添加 `(void)param;` 显式消除编译警告。",
    ),
    (
        re.compile(r"comparison of integer expressions of different signedness|sign-compare", re.IGNORECASE),
        "GCC_SIGN_COMPARE",
        "compile",
        "有符号整数与无符号整数直接比较，在计数器或长度边界下可能产生隐蔽逻辑 Bug。",
        "统一循环变量与边界常量类型为 uint32_t 或 size_t。",
    ),
    (
        re.compile(r"is used uninitialized|may be used uninitialized", re.IGNORECASE),
        "GCC_UNINITIALIZED",
        "compile",
        "局部变量可能在未赋值前被读取，导致固件行为不可预测。",
        "声明局部变量或初始化结构体时显式清零（如 `= 0` 或 `= {0}`）。",
    ),
    (
        re.compile(r"control reaches end of non-void function", re.IGNORECASE),
        "GCC_MISSING_RETURN",
        "compile",
        "非 void 函数存在未返回值的控制流路径。",
        "为所有条件分支和函数末尾补充明确的 return 语句。",
    ),
    (
        re.compile(r"undefined reference to|Undefined symbol", re.IGNORECASE),
        "LD_UNDEFINED_REF",
        "linker",
        "链接阶段找不到函数或全局变量的实际定义（符号未解析）。",
        "确认实现该符号的 .c 文件已放在 firmware/ 目录下参与编译，检查拼写/extern 声明，或避免在 -nostdlib 裸机工程中直接调用未链接的 libc 符号。",
    ),
    (
        re.compile(r"multiple definition of|Multiply defined symbol", re.IGNORECASE),
        "LD_MULTIPLE_DEF",
        "linker",
        "多个目标文件 (.o) 重复定义了同一全局符号。",
        "不要在 .h 头文件中直接定义全局变量或非 inline 函数；变量改为 extern 并在单个 .c 中定义，头文件工具函数加 static inline。",
    ),
    (
        re.compile(r"region\s+[`'\" ]*FLASH[`'\" ]*\s+overflowed|will not fit in region\s+[`'\" ]*FLASH", re.IGNORECASE),
        "LD_FLASH_OVERFLOW",
        "linker",
        "编译生成的代码与只读常量超出 MCU 片上 Flash 容量。",
        "开启 -Os 与 -ffunction-sections -fdata-sections -Wl,--gc-sections，移除 printf 浮点格式化或大数组，或检查 .ld 链接脚本的 FLASH LENGTH。",
    ),
    (
        re.compile(r"region\s+[`'\" ]*(?:S?RAM)[`'\" ]*\s+overflowed|will not fit in region\s+[`'\" ]*(?:S?RAM)", re.IGNORECASE),
        "LD_RAM_OVERFLOW",
        "linker",
        "全局/静态变量（.data + .bss）超出 MCU 片上 SRAM 容量。",
        "缩小全局收发缓冲区/DMA 缓冲大小，将只读查找表加 const 移入 Flash，并核对 .ld 文件中的 RAM LENGTH。",
    ),
    (
        re.compile(r"cannot find -l", re.IGNORECASE),
        "LD_MISSING_LIB",
        "linker",
        "链接器找不到指定的静态库文件。",
        "检查工具链安装完整性，或在裸机工程中移除多余的 -l 库依赖（保留 libgcc.a 即可）。",
    ),
    (
        re.compile(r"cannot find entry symbol", re.IGNORECASE),
        "LD_MISSING_ENTRY",
        "linker",
        "链接脚本指定的程序入口符号（通常为 Reset_Handler）缺失。",
        "确认启动文件 startup_*.s 已加入编译，且向量表与 .ld 中的 ENTRY(Reset_Handler) 名称一致。",
    ),
    (
        re.compile(r"ld returned \d+ exit status", re.IGNORECASE),
        "LD_LINK_FAILED",
        "linker",
        "GNU 链接器以非零状态退出，未能生成 .elf 镜像。",
        "优先根据上方具体的未定义符号、重复定义或 Flash/RAM 溢出条目逐项修复。",
    ),
]


def explain_diagnostic_rule(
    code: str,
    message: str,
    category: str = "compile",
) -> Dict[str, str]:
    """Return normalized error code, category, Chinese explanation & suggested fix."""
    msg = str(message or "").strip()
    norm_code = str(code or "").strip()

    for pattern, rule_code, rule_cat, expl, fix in _MESSAGE_RULES:
        if pattern.search(msg):
            return {
                "code": norm_code or rule_code,
                "category": rule_cat or category,
                "explanation": expl,
                "suggested_fix": fix,
            }

    if norm_code.startswith("-W"):
        return {
            "code": norm_code,
            "category": category or "compile",
            "explanation": f"触发编译器告警规则 {norm_code}。",
            "suggested_fix": "根据报错位置核对变量类型、作用域与边界条件，以 0 Error / 0 Warning 为目标清理隐患。",
        }

    if category == "linker":
        return {
            "code": norm_code or "LD_ERROR",
            "category": "linker",
            "explanation": "固件链接阶段出错，导致无法生成最终 .elf/.hex/.bin 烧录镜像。",
            "suggested_fix": "检查所有 .c/.s 源文件、函数符号定义以及 .ld 链接脚本中的 Flash/RAM 内存分区配置。",
        }

    return {
        "code": norm_code or "GCC_DIAGNOSTIC",
        "category": category or "compile",
        "explanation": "编译器在当前位置检测到语法或语义问题。",
        "suggested_fix": "定位到对应文件行号，结合报错上下文检查声明、类型及宏展开结果。",
    }


# ---------------------------------------------------------------------------
# Line parsers (ARM-GCC, GNU ld, Keil UV4)
# ---------------------------------------------------------------------------

# Standard GCC/Clang format:
#   /path/to/file.c:42:15: error: message [-Wflag]
#   C:\path\file.c:42: warning: message
_GCC_DIAG_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:[\\/])?[^:\r\n]+?):(?P<line>\d+)(?::(?P<col>\d+))?:\s*"
    r"(?P<sev>fatal error|error|warning|note):\s*(?P<msg>.+?)\s*$",
    re.IGNORECASE,
)

# GNU ld line with file:line:
#   /path/to/main.c:88: undefined reference to `foo'
#   src/main.c:88:(.text.main+0x12): undefined reference to `foo'
_LD_FILE_LINE_RE = re.compile(
    r"^(?:[^\r\n]*?\bld(?:\.exe)?:\s*)?(?P<file>(?:[A-Za-z]:[\\/])?[^:\r\n]+\.(?:c|cc|cpp|h|hpp|s|S|o)):(?P<line>\d+)"
    r"(?::\([^)]*\))?:\s*(?P<msg>(?:undefined reference to|multiple definition of|first defined here|more undefined references to).+?)\s*$",
    re.IGNORECASE,
)

# GNU ld general diagnostic without line number:
#   .../bin/ld: region `FLASH' overflowed by 256 bytes
#   .../bin/ld: firmware.elf section `.text' will not fit in region `FLASH'
#   .../bin/ld: build/main.o:(.bss+0x0): multiple definition of `x'
#   .../bin/ld: cannot find -lm
_LD_GENERAL_RE = re.compile(
    r"^(?:[^\r\n]*?\bld(?:\.exe)?|collect2(?:\.exe)?):\s*(?:error:\s*)?"
    r"(?:(?P<file>(?:[A-Za-z]:[\\/])?[^:\r\n]+\.(?:c|cc|cpp|h|hpp|s|S|o|ld|elf))(?::\([^)]*\))?:\s*)?"
    r"(?P<msg>(?:undefined reference to|multiple definition of|region\s+[`'\" ]*\w+[`'\" ]*\s+overflowed|"
    r".*will not fit in region.*|cannot find\s+(?:-l\S+|entry symbol.*)|ld returned \d+ exit status|error:.*).+?)\s*$",
    re.IGNORECASE,
)

# Keil UV4 / ArmClang format:
#   src\main.c(42): error:  #20: identifier "FOO" is undefined
#   src\main.c(42,15): warning C123: ...
_KEIL_DIAG_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:[\\/])?[^(\r\n]+?)\((?P<line>\d+)(?:,(?P<col>\d+))?\):\s*"
    r"(?P<sev>fatal error|error|warning)\s*(?P<code>[A-Z]\d+|#\d+)?:?\s*(?P<msg>.+?)\s*$",
    re.IGNORECASE,
)

# Keil Linker format:
#   Error: L6218E: Undefined symbol foo (referred from main.o).
_KEIL_LD_RE = re.compile(
    r"^(?P<sev>Error|Warning):\s*(?P<code>L\d+[EW]):\s*(?P<msg>.+?)\s*$",
    re.IGNORECASE,
)

_TRAILING_WFLAG_RE = re.compile(r"\s*\[(-W[A-Za-z0-9_=+-]+)\]\s*$")


def _normalize_file_path(raw_file: str, project_dir: str = "") -> Tuple[str, str]:
    """Normalize a compiler-reported path into (project_rel_or_clean, firmware_rel)."""
    cleaned = str(raw_file or "").strip().strip('"').strip("'")
    if not cleaned:
        return "", ""

    # Strip leading decorator tokens like "[✗ FAIL] " if any leaked
    cleaned = re.sub(r"^\[[^\]]+\]\s*", "", cleaned).strip()

    proj_abs = os.path.abspath(project_dir) if project_dir else ""
    fw_abs = os.path.join(proj_abs, "firmware") if proj_abs else ""

    norm_rel = cleaned.replace("\\", "/")
    fw_rel = norm_rel

    if proj_abs:
        candidate = cleaned
        if not os.path.isabs(candidate):
            if os.path.exists(os.path.join(proj_abs, candidate)):
                candidate = os.path.join(proj_abs, candidate)
            elif os.path.exists(os.path.join(fw_abs, candidate)):
                candidate = os.path.join(fw_abs, candidate)
        if os.path.isabs(candidate):
            cand_abs = os.path.abspath(candidate)
            try:
                common = os.path.commonpath([proj_abs, cand_abs])
            except ValueError:
                common = ""
            if common == proj_abs:
                norm_rel = os.path.relpath(cand_abs, proj_abs).replace("\\", "/")
            if fw_abs:
                try:
                    common_fw = os.path.commonpath([fw_abs, cand_abs])
                except ValueError:
                    common_fw = ""
                if common_fw == fw_abs:
                    fw_rel = os.path.relpath(cand_abs, fw_abs).replace("\\", "/")
                elif norm_rel.startswith("firmware/"):
                    fw_rel = norm_rel[len("firmware/"):]

    if fw_rel.startswith("firmware/"):
        fw_rel = fw_rel[len("firmware/"):]
    return norm_rel, fw_rel


def _extract_wflag(message: str) -> Tuple[str, str]:
    m = _TRAILING_WFLAG_RE.search(message)
    if m:
        flag = m.group(1)
        clean_msg = message[: m.start()].strip()
        return clean_msg, flag
    return message.strip(), ""


def build_fix_prompt_snippet(diagnostics: Dict[str, Any], max_items: int = 12) -> str:
    """Build a concise Markdown diagnostic summary ready to inject into Virgil's prompt."""
    errors = diagnostics.get("errors") or []
    warnings = diagnostics.get("warnings") or []
    if not errors and not warnings:
        return "当前固件编译 0 Error / 0 Warning，无待修复报错。"

    lines: List[str] = [
        f"请修复当前工程固件编译诊断（共 {len(errors)} 个 Error，{len(warnings)} 个 Warning）：",
    ]
    for idx, item in enumerate(errors[:max_items], 1):
        loc = item.get("file") or "<linker>"
        if item.get("line"):
            loc += f":{item['line']}"
            if item.get("column"):
                loc += f":{item['column']}"
        lines.append(
            f"{idx}. [ERROR/{item.get('code', 'GCC')}] `{loc}` — {item.get('message', '')}\n"
            f"   建议方向：{item.get('suggested_fix', '')}"
        )
    if len(errors) < max_items and warnings:
        rem = max_items - len(errors)
        for idx, item in enumerate(warnings[:rem], len(errors) + 1):
            loc = item.get("file") or "<compiler>"
            if item.get("line"):
                loc += f":{item['line']}"
            lines.append(
                f"{idx}. [WARN/{item.get('code', 'GCC')}] `{loc}` — {item.get('message', '')}"
            )
    lines.append("修复后请重新执行固件编译验证，直至达成 0 Error / 0 Warning。")
    return "\n".join(lines)


def parse_compiler_diagnostics(
    log_text: str,
    project_dir: str = "",
    max_errors: int = 100,
    max_warnings: int = 100,
) -> Dict[str, Any]:
    """Parse raw GCC/ld/PlatformIO/Keil build logs into structured diagnostics.

    Returns:
        {
            "errors": [...],
            "warnings": [...],
            "notes": [...],
            "error_count": int,
            "warning_count": int,
            "total_count": int,
            "summary": str,
            "fix_prompt_snippet": str,
        }
    """
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    notes: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str, Optional[int], Optional[int], str]] = set()

    def _add_item(
        severity: str,
        raw_file: str,
        line: Optional[int],
        col: Optional[int],
        message: str,
        explicit_code: str = "",
        category_hint: str = "compile",
    ) -> None:
        sev = "error" if "error" in severity.lower() else (
            "warning" if "warn" in severity.lower() else "note"
        )
        clean_msg, wflag = _extract_wflag(message)
        norm_file, fw_rel = _normalize_file_path(raw_file, project_dir)
        dedup_key = (sev, norm_file, line, col, clean_msg)
        if dedup_key in seen:
            return
        seen.add(dedup_key)

        rule_info = explain_diagnostic_rule(
            code=explicit_code or wflag,
            message=clean_msg,
            category=category_hint,
        )
        entry: Dict[str, Any] = {
            "severity": sev,
            "category": rule_info["category"],
            "code": rule_info["code"],
            "file": norm_file,
            "firmware_rel_path": fw_rel,
            "filename": os.path.basename(norm_file) if norm_file else "",
            "raw_file": str(raw_file or "").strip(),
            "line": line,
            "column": col,
            "message": clean_msg,
            "explanation": rule_info["explanation"],
            "suggested_fix": rule_info["suggested_fix"],
        }
        if sev == "error":
            if len(errors) < max_errors:
                errors.append(entry)
        elif sev == "warning":
            if len(warnings) < max_warnings:
                warnings.append(entry)
        else:
            if len(notes) < 50:
                notes.append(entry)

    for raw_line in str(log_text or "").splitlines():
        line_str = raw_line.strip()
        if not line_str:
            continue
        # Skip internal TurboPCB status prefix lines that don't embed compiler errors
        if line_str.startswith(("[✓ ", "[📦 ", "· Flash", "· SRAM")):
            continue
        # Strip "[! LINK] 链接提示: " wrapper if present on the same line
        if line_str.startswith("[! LINK]"):
            line_str = re.sub(r"^\[!\s*LINK\]\s*(?:链接提示:\s*)?", "", line_str).strip()

        # 1. Standard ARM-GCC / Clang error|warning|note
        m = _GCC_DIAG_RE.match(line_str)
        if m:
            raw_f = m.group("file").strip()
            # Ignore false matches where "file" is actually "collect2" or "arm-none-eabi-ld"
            if not re.search(r"\b(?:ld|collect2)(?:\.exe)?$", raw_f, re.IGNORECASE):
                _add_item(
                    severity=m.group("sev"),
                    raw_file=raw_f,
                    line=int(m.group("line")),
                    col=int(m.group("col")) if m.group("col") else None,
                    message=m.group("msg"),
                    category_hint="compile",
                )
                continue

        # 2. GNU ld file:line error (undefined reference / multiple definition)
        m = _LD_FILE_LINE_RE.match(line_str)
        if m:
            msg = m.group("msg").strip()
            sev = "note" if msg.lower().startswith("first defined here") else "error"
            _add_item(
                severity=sev,
                raw_file=m.group("file"),
                line=int(m.group("line")),
                col=None,
                message=msg,
                category_hint="linker",
            )
            continue

        # 3. GNU ld general linker errors (FLASH/RAM overflow, missing lib, ld returned 1)
        m = _LD_GENERAL_RE.match(line_str)
        if m:
            msg = m.group("msg").strip()
            # Avoid redundant generic `ld returned 1` if we already captured specific linker errors
            if re.search(r"ld returned \d+ exit status", msg, re.IGNORECASE) and any(
                e["category"] == "linker" for e in errors
            ):
                continue
            _add_item(
                severity="error",
                raw_file=m.group("file") or "",
                line=None,
                col=None,
                message=msg,
                category_hint="linker",
            )
            continue

        # 4. Keil UV4 / ArmClang file(line[,col]): error/warning
        m = _KEIL_DIAG_RE.match(line_str)
        if m:
            _add_item(
                severity=m.group("sev"),
                raw_file=m.group("file"),
                line=int(m.group("line")),
                col=int(m.group("col")) if m.group("col") else None,
                message=m.group("msg"),
                explicit_code=m.group("code") or "",
                category_hint="compile",
            )
            continue

        # 5. Keil Linker Error: L6218E: ...
        m = _KEIL_LD_RE.match(line_str)
        if m:
            _add_item(
                severity=m.group("sev"),
                raw_file="",
                line=None,
                col=None,
                message=m.group("msg"),
                explicit_code=m.group("code") or "",
                category_hint="linker",
            )
            continue

    err_n = len(errors)
    warn_n = len(warnings)
    if err_n == 0 and warn_n == 0:
        summary = "编译诊断通过：0 Error / 0 Warning"
    elif err_n == 0:
        summary = f"编译通过，但存在 {warn_n} 条 Warning 建议清理"
    else:
        top_codes = ", ".join(dict.fromkeys(e["code"] for e in errors[:3]))
        summary = f"编译失败：{err_n} Error / {warn_n} Warning（主要问题：{top_codes}）"

    result: Dict[str, Any] = {
        "errors": errors,
        "warnings": warnings,
        "notes": notes,
        "error_count": err_n,
        "warning_count": warn_n,
        "total_count": err_n + warn_n,
        "summary": summary,
    }
    result["fix_prompt_snippet"] = build_fix_prompt_snippet(result)
    return result
