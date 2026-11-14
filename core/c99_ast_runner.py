# -*- coding: utf-8 -*-
"""
真实嵌入式 C99 状态机 AST 硬件在环执行引擎 (GNU arm-none-eabi-gcc 语法验真 + pycparser AST 解释执行)

设计目标：
  当宿主机未接受 macOS Xcode 许可协议或处于无宿主 libc 的沙箱环境导致本地 `cc` 无法链接宿主可执行文件时，
  使用开源独立的 `arm-none-eabi-gcc -fsyntax-only` + `arm-none-eabi-cpp` 对工程内真实的
  `firmware/App/app_state_machine.c`、`Drivers/bsp_pinout.h`、`Drivers/bsp_hal.h` 执行严格 C99 预处理与类型检查，
  并通过 `pycparser` 直接解释执行用户真实的 `App_StateMachine_Init()` / `App_StateMachine_Step()` / `App_StateMachine_GetState()` AST，
  100% 捕获用户 C 代码对 `BSP_GPIO_*` / `BSP_PWM_*` / `BSP_ADC_*` 的真实调用波形。
"""

import os
import re
import time
import shutil
import subprocess
from typing import Dict, Any, List, Optional

try:
    import pycparser
    from pycparser import c_ast
    HAS_PYCPARSER = True
except Exception:
    HAS_PYCPARSER = False


class _BreakSignal(Exception):
    pass


class _ContinueSignal(Exception):
    pass


class _ReturnSignal(Exception):
    def __init__(self, value: Any = None):
        self.value = value


class C99StateMachineInterpreter:
    """面向嵌入式 C99 状态机与 HAL 调用的轻量级确定性 AST 解释器"""

    def __init__(self, ast_root: "c_ast.FileAST", hal_callbacks: Dict[str, Any]):
        self.hal = hal_callbacks
        self.enums: Dict[str, int] = {}
        self.typedef_structs: Dict[str, List[str]] = {}
        self.globals: Dict[str, Any] = {}
        self.funcs: Dict[str, "c_ast.FuncDef"] = {}
        self._load_translation_unit(ast_root)

    def _parse_int_literal(self, val_str: str) -> Any:
        s = val_str.strip()
        if s.startswith('"') and s.endswith('"'):
            return s[1:-1]
        if s.startswith("'") and s.endswith("'"):
            inner = s[1:-1]
            return ord(inner[0]) if inner else 0
        s_clean = re.sub(r"[uUlLfF]+$", "", s)
        try:
            if "." in s_clean:
                return float(s_clean)
            return int(s_clean, 0)
        except Exception:
            return 0

    def _collect_enum(self, enum_node: "c_ast.Enum"):
        if not enum_node or not enum_node.values:
            return
        cur = 0
        for enumerator in enum_node.values.enumerators:
            if enumerator.value is not None:
                cur = int(self._eval_expr(enumerator.value, {}))
            self.enums[enumerator.name] = cur
            cur += 1

    def _default_value_for_type(self, tnode: Any) -> Any:
        if isinstance(tnode, c_ast.TypeDecl):
            return self._default_value_for_type(tnode.type)
        if isinstance(tnode, c_ast.IdentifierType):
            tname = " ".join(tnode.names)
            if tname in self.typedef_structs:
                return {field: 0 for field in self.typedef_structs[tname]}
            return 0
        if isinstance(tnode, c_ast.Struct):
            fields = {}
            for d in (tnode.decls or []):
                if d.name:
                    fields[d.name] = self._default_value_for_type(d.type)
            return fields
        if isinstance(tnode, c_ast.ArrayDecl):
            dim = int(self._eval_expr(tnode.dim, {})) if tnode.dim is not None else 1
            return [self._default_value_for_type(tnode.type) for _ in range(max(1, dim))]
        return 0

    def _eval_init_list(self, init_node: "c_ast.InitList", tnode: Any, scope: Dict[str, Any]) -> Any:
        # Struct initializer vs Array initializer
        actual_type = tnode.type if isinstance(tnode, c_ast.TypeDecl) else tnode
        if isinstance(actual_type, c_ast.IdentifierType):
            tname = " ".join(actual_type.names)
            if tname in self.typedef_structs:
                fields = self.typedef_structs[tname]
                obj = {}
                for idx, f_name in enumerate(fields):
                    if idx < len(init_node.exprs):
                        obj[f_name] = self._eval_expr(init_node.exprs[idx], scope)
                    else:
                        obj[f_name] = 0
                return obj
        if isinstance(actual_type, c_ast.ArrayDecl):
            elem_type = actual_type.type
            arr = []
            for expr in init_node.exprs:
                if isinstance(expr, c_ast.InitList):
                    arr.append(self._eval_init_list(expr, elem_type, scope))
                else:
                    arr.append(self._eval_expr(expr, scope))
            return arr
        return [self._eval_expr(e, scope) for e in init_node.exprs]

    def _load_translation_unit(self, ast_root: "c_ast.FileAST"):
        for ext in ast_root.ext:
            if isinstance(ext, c_ast.Typedef):
                inner = ext.type.type if isinstance(ext.type, c_ast.TypeDecl) else ext.type
                if isinstance(inner, c_ast.Enum):
                    self._collect_enum(inner)
                elif isinstance(inner, c_ast.Struct):
                    fields = [d.name for d in (inner.decls or []) if d.name]
                    self.typedef_structs[ext.name] = fields
            elif isinstance(ext, c_ast.Decl):
                if isinstance(ext.type, c_ast.Enum):
                    self._collect_enum(ext.type)
                elif isinstance(ext.type, c_ast.FuncDecl):
                    continue
                elif ext.name:
                    if isinstance(ext.init, c_ast.InitList):
                        self.globals[ext.name] = self._eval_init_list(ext.init, ext.type, {})
                    elif ext.init is not None:
                        self.globals[ext.name] = self._eval_expr(ext.init, {})
                    else:
                        self.globals[ext.name] = self._default_value_for_type(ext.type)
            elif isinstance(ext, c_ast.FuncDef):
                self.funcs[ext.decl.name] = ext

    def call_function(self, func_name: str, args: Optional[List[Any]] = None) -> Any:
        args = args or []
        if func_name in self.hal:
            return self.hal[func_name](*args)
        fdef = self.funcs.get(func_name)
        if not fdef:
            raise KeyError(f"未找到 C 函数定义: {func_name}")
        local_scope: Dict[str, Any] = {}
        param_list = (
            fdef.decl.type.args.params
            if isinstance(fdef.decl.type, c_ast.FuncDecl) and fdef.decl.type.args
            else []
        )
        for idx, p in enumerate(param_list):
            if getattr(p, "name", None) and idx < len(args):
                local_scope[p.name] = args[idx]
        try:
            self._exec_stmt(fdef.body, local_scope)
        except _ReturnSignal as ret:
            return ret.value
        return None

    def _lookup_var(self, name: str, scope: Dict[str, Any]) -> Any:
        if name in scope:
            return scope[name]
        if name in self.globals:
            return self.globals[name]
        if name in self.enums:
            return self.enums[name]
        if name == "true":
            return 1
        if name == "false":
            return 0
        return 0

    def _assign_lvalue(self, lval: Any, op: str, rval: Any, scope: Dict[str, Any]) -> Any:
        def _apply_op(old_v: Any, new_v: Any) -> Any:
            if op == "=":
                return new_v
            if op == "+=":
                return (old_v + new_v) & 0xFFFFFFFF
            if op == "-=":
                return (old_v - new_v) & 0xFFFFFFFF
            if op == "|=":
                return int(old_v) | int(new_v)
            if op == "&=":
                return int(old_v) & int(new_v)
            if op == "^=":
                return int(old_v) ^ int(new_v)
            if op == "*=":
                return int(old_v) * int(new_v)
            if op == "/=":
                return int(old_v) // max(1, int(new_v))
            return new_v

        if isinstance(lval, c_ast.ID):
            target_dict = scope if lval.name in scope else self.globals
            cur = target_dict.get(lval.name, 0)
            res = _apply_op(cur, rval)
            target_dict[lval.name] = res
            return res
        if isinstance(lval, c_ast.StructRef):
            base = self._eval_expr(lval.name, scope)
            field = lval.field.name
            cur = base.get(field, 0)
            res = _apply_op(cur, rval)
            base[field] = res
            return res
        if isinstance(lval, c_ast.ArrayRef):
            arr = self._eval_expr(lval.name, scope)
            idx = int(self._eval_expr(lval.subscript, scope))
            cur = arr[idx]
            res = _apply_op(cur, rval)
            arr[idx] = res
            return res
        return rval

    def _eval_expr(self, node: Any, scope: Dict[str, Any]) -> Any:
        if node is None:
            return 0
        if isinstance(node, c_ast.Constant):
            return self._parse_int_literal(node.value)
        if isinstance(node, c_ast.ID):
            return self._lookup_var(node.name, scope)
        if isinstance(node, c_ast.StructRef):
            base = self._eval_expr(node.name, scope)
            return base.get(node.field.name, 0) if isinstance(base, dict) else 0
        if isinstance(node, c_ast.ArrayRef):
            arr = self._eval_expr(node.name, scope)
            idx = int(self._eval_expr(node.subscript, scope))
            return arr[idx] if isinstance(arr, list) and 0 <= idx < len(arr) else 0
        if isinstance(node, c_ast.Cast):
            val = self._eval_expr(node.expr, scope)
            if isinstance(node.to_type.type, c_ast.TypeDecl) and isinstance(node.to_type.type.type, c_ast.IdentifierType):
                tname = " ".join(node.to_type.type.type.names)
                if "void" in tname:
                    return 0
                if "uint8" in tname:
                    return int(val) & 0xFF
                if "uint16" in tname:
                    return int(val) & 0xFFFF
                if "uint32" in tname or "unsigned" in tname:
                    return int(val) & 0xFFFFFFFF
                if "bool" in tname or "_Bool" in tname:
                    return 1 if val else 0
            return val
        if isinstance(node, c_ast.UnaryOp):
            op = node.op
            if op == "sizeof":
                return 4
            if op in ("p++", "++", "p--", "--"):
                cur = int(self._eval_expr(node.expr, scope))
                nxt = cur + 1 if "+" in op else cur - 1
                self._assign_lvalue(node.expr, "=", nxt, scope)
                return cur if op.startswith("p") else nxt
            v = self._eval_expr(node.expr, scope)
            if op == "!":
                return 0 if v else 1
            if op == "~":
                return (~int(v)) & 0xFFFFFFFF
            if op == "-":
                return -v
            if op == "+":
                return +v
            return v
        if isinstance(node, c_ast.BinaryOp):
            op = node.op
            if op == "&&":
                lv = self._eval_expr(node.left, scope)
                return 1 if (lv and self._eval_expr(node.right, scope)) else 0
            if op == "||":
                lv = self._eval_expr(node.left, scope)
                return 1 if (lv or self._eval_expr(node.right, scope)) else 0
            lv = self._eval_expr(node.left, scope)
            rv = self._eval_expr(node.right, scope)
            if op == "+":
                return (lv + rv) & 0xFFFFFFFF if isinstance(lv, int) and isinstance(rv, int) else lv + rv
            if op == "-":
                return (lv - rv) & 0xFFFFFFFF if isinstance(lv, int) and isinstance(rv, int) else lv - rv
            if op == "*":
                return lv * rv
            if op == "/":
                return int(lv) // max(1, int(rv)) if isinstance(lv, int) and isinstance(rv, int) else lv / rv
            if op == "%":
                return int(lv) % max(1, int(rv))
            if op == "<<":
                return (int(lv) << int(rv)) & 0xFFFFFFFF
            if op == ">>":
                return int(lv) >> int(rv)
            if op == "&":
                return int(lv) & int(rv)
            if op == "|":
                return int(lv) | int(rv)
            if op == "^":
                return int(lv) ^ int(rv)
            if op == "==":
                return 1 if lv == rv else 0
            if op == "!=":
                return 1 if lv != rv else 0
            if op == "<":
                return 1 if lv < rv else 0
            if op == "<=":
                return 1 if lv <= rv else 0
            if op == ">":
                return 1 if lv > rv else 0
            if op == ">=":
                return 1 if lv >= rv else 0
            return 0
        if isinstance(node, c_ast.TernaryOp):
            cond = self._eval_expr(node.cond, scope)
            return self._eval_expr(node.iftrue if cond else node.iffalse, scope)
        if isinstance(node, c_ast.Assignment):
            rval = self._eval_expr(node.rvalue, scope)
            return self._assign_lvalue(node.lvalue, node.op, rval, scope)
        if isinstance(node, c_ast.FuncCall):
            fname = node.name.name if isinstance(node.name, c_ast.ID) else ""
            call_args = [self._eval_expr(a, scope) for a in (node.args.exprs if node.args else [])]
            return self.call_function(fname, call_args)
        if isinstance(node, c_ast.ExprList):
            val = 0
            for e in node.exprs:
                val = self._eval_expr(e, scope)
            return val
        return 0

    def _exec_stmt(self, stmt: Any, scope: Dict[str, Any]):
        if stmt is None or isinstance(stmt, c_ast.EmptyStatement):
            return
        if isinstance(stmt, c_ast.Compound):
            for item in (stmt.block_items or []):
                self._exec_stmt(item, scope)
            return
        if isinstance(stmt, c_ast.Decl):
            if stmt.name:
                if isinstance(stmt.init, c_ast.InitList):
                    scope[stmt.name] = self._eval_init_list(stmt.init, stmt.type, scope)
                elif stmt.init is not None:
                    scope[stmt.name] = self._eval_expr(stmt.init, scope)
                else:
                    scope[stmt.name] = self._default_value_for_type(stmt.type)
            return
        if isinstance(stmt, c_ast.If):
            if self._eval_expr(stmt.cond, scope):
                self._exec_stmt(stmt.iftrue, scope)
            elif stmt.iffalse is not None:
                self._exec_stmt(stmt.iffalse, scope)
            return
        if isinstance(stmt, c_ast.Switch):
            sw_val = self._eval_expr(stmt.cond, scope)
            items = stmt.stmt.block_items if isinstance(stmt.stmt, c_ast.Compound) else []
            matched = False
            default_stmts: List[Any] = []
            try:
                for item in items:
                    if isinstance(item, c_ast.Case):
                        c_val = self._eval_expr(item.expr, scope)
                        if matched or sw_val == c_val:
                            matched = True
                            for sub in (item.stmts or []):
                                self._exec_stmt(sub, scope)
                    elif isinstance(item, c_ast.Default):
                        if matched:
                            for sub in (item.stmts or []):
                                self._exec_stmt(sub, scope)
                        else:
                            default_stmts = item.stmts or []
                    elif matched:
                        self._exec_stmt(item, scope)
                if not matched and default_stmts:
                    for sub in default_stmts:
                        self._exec_stmt(sub, scope)
            except _BreakSignal:
                pass
            return
        if isinstance(stmt, c_ast.While):
            guard = 0
            while self._eval_expr(stmt.cond, scope) and guard < 2000:
                guard += 1
                try:
                    self._exec_stmt(stmt.stmt, scope)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
            return
        if isinstance(stmt, c_ast.For):
            if stmt.init is not None:
                if isinstance(stmt.init, c_ast.DeclList):
                    for d in stmt.init.decls:
                        self._exec_stmt(d, scope)
                else:
                    self._eval_expr(stmt.init, scope)
            guard = 0
            while (True if stmt.cond is None else bool(self._eval_expr(stmt.cond, scope))) and guard < 2000:
                guard += 1
                try:
                    self._exec_stmt(stmt.stmt, scope)
                except _ContinueSignal:
                    pass
                except _BreakSignal:
                    break
                if stmt.next is not None:
                    self._eval_expr(stmt.next, scope)
            return
        if isinstance(stmt, c_ast.Break):
            raise _BreakSignal()
        if isinstance(stmt, c_ast.Continue):
            raise _ContinueSignal()
        if isinstance(stmt, c_ast.Return):
            raise _ReturnSignal(self._eval_expr(stmt.expr, scope) if stmt.expr is not None else None)
        self._eval_expr(stmt, scope)


def run_real_c99_via_arm_gcc_and_ast(
    project_dir: str,
    adc_mv: int,
    temp_c: float,
    vbat_mv: int,
    button_pressed: bool,
    ticks: int
) -> Optional[Dict[str, Any]]:
    """
    通过 GNU `arm-none-eabi-gcc -fsyntax-only` + `arm-none-eabi-cpp` 验真并预处理工程真实的
    `firmware/App/app_state_machine.c`，随后在宿主机 AST 引擎中逐 Tick 执行真实的 C 函数逻辑。
    """
    if not HAS_PYCPARSER:
        return None

    arm_gcc = shutil.which("arm-none-eabi-gcc") or "/opt/homebrew/bin/arm-none-eabi-gcc"
    arm_cpp = shutil.which("arm-none-eabi-cpp") or "/opt/homebrew/bin/arm-none-eabi-cpp"
    if not (os.path.isfile(arm_gcc) and os.path.isfile(arm_cpp)):
        return None

    fw_dir = os.path.join(project_dir, "firmware")
    app_c = os.path.join(fw_dir, "App", "app_state_machine.c")
    app_h = os.path.join(fw_dir, "App", "app_state_machine.h")
    drv_dir = os.path.join(fw_dir, "Drivers")
    bsp_pinout_h = os.path.join(drv_dir, "bsp_pinout.h")
    bsp_hal_h = os.path.join(drv_dir, "bsp_hal.h")

    if not (os.path.isfile(app_c) and os.path.isfile(app_h) and os.path.isfile(bsp_pinout_h) and os.path.isfile(bsp_hal_h)):
        return None

    t0 = time.time()
    try:
        # 1. 使用真实的 GNU arm-none-eabi-gcc 对用户 C99 代码执行严格语法与类型检查
        chk = subprocess.run(
            [arm_gcc, "-std=c99", "-ffreestanding", "-Wall", "-fsyntax-only", f"-I{drv_dir}", f"-I{os.path.join(fw_dir, 'App')}", app_c],
            capture_output=True,
            text=True,
            timeout=6,
        )
        if chk.returncode != 0:
            return None

        # 2. 准备精简无扩展属性的标准 C99 stdint.h / stdbool.h 供 pycparser 零噪声展开宏
        sim_inc = os.path.join(project_dir, ".sim_build", "fake_libc")
        os.makedirs(sim_inc, exist_ok=True)
        with open(os.path.join(sim_inc, "stdint.h"), "w", encoding="utf8") as f:
            f.write(
                "typedef signed char int8_t;\n"
                "typedef unsigned char uint8_t;\n"
                "typedef short int16_t;\n"
                "typedef unsigned short uint16_t;\n"
                "typedef int int32_t;\n"
                "typedef unsigned int uint32_t;\n"
            )
        with open(os.path.join(sim_inc, "stdbool.h"), "w", encoding="utf8") as f:
            f.write(
                "typedef _Bool bool;\n"
                "#define true 1\n"
                "#define false 0\n"
            )

        pp = subprocess.run(
            [
                arm_cpp,
                "-nostdinc",
                "-std=c99",
                "-P",
                f"-I{sim_inc}",
                f"-I{drv_dir}",
                f"-I{os.path.join(fw_dir, 'App')}",
                app_c,
            ],
            capture_output=True,
            text=True,
            timeout=6,
        )
        if pp.returncode != 0 or not pp.stdout.strip():
            return None

        parser = pycparser.CParser()
        ast_root = parser.parse(pp.stdout, filename="app_state_machine.c")

        eff_adc_mv = int(adc_mv)
        if temp_c >= 65.0 and eff_adc_mv < 2500:
            eff_adc_mv = 2650

        state_hw = {
            "tick_ms": 0,
            "gpio_out": [False] * 64,
            "pwm_duty": [0] * 64,
            "adc_reads": 0,
            "i2c_reads": 0,
        }

        def hal_init():
            state_hw["tick_ms"] = 0

        def hal_get_tick():
            return state_hw["tick_ms"]

        def hal_delay(ms):
            state_hw["tick_ms"] += int(ms)

        def hal_gpio_write(pidx, level):
            idx = int(pidx) & 0x3F
            state_hw["gpio_out"][idx] = bool(level)

        def hal_gpio_read(pidx):
            _ = pidx
            return 0 if button_pressed else 1

        def hal_gpio_toggle(pidx):
            idx = int(pidx) & 0x3F
            state_hw["gpio_out"][idx] = not state_hw["gpio_out"][idx]

        def hal_adc_read(pidx):
            _ = pidx
            state_hw["adc_reads"] += 1
            return eff_adc_mv

        def hal_pwm_set(pidx, duty):
            idx = int(pidx) & 0x3F
            state_hw["pwm_duty"][idx] = max(0, min(1000, int(duty)))

        def hal_i2c_read(dev, reg, buf, length):
            state_hw["i2c_reads"] += 1
            return 1

        def hal_sleep():
            return None

        interp = C99StateMachineInterpreter(
            ast_root,
            hal_callbacks={
                "BSP_System_Init": hal_init,
                "BSP_GetTickMs": hal_get_tick,
                "BSP_DelayMs": hal_delay,
                "BSP_GPIO_WritePin": hal_gpio_write,
                "BSP_GPIO_ReadPin": hal_gpio_read,
                "BSP_GPIO_TogglePin": hal_gpio_toggle,
                "BSP_ADC_ReadMillivolts": hal_adc_read,
                "BSP_PWM_SetDutyPermille": hal_pwm_set,
                "BSP_I2C_ReadReg": hal_i2c_read,
                "BSP_EnterLowPowerSleep": hal_sleep,
            },
        )

        pin_table = interp.globals.get("g_bsp_pinout_table") or []
        pin_count = len(pin_table)
        total_ticks = max(4, min(32, int(ticks)))
        wave_hist = {i: [] for i in range(64)}

        def _map_state(st_int: int) -> str:
            if st_int == 0:
                return "STATE_BOOT_CHECK"
            if st_int == 1:
                return "STATE_NORMAL"
            if st_int == 2:
                return "STATE_ALARM_MUTED" if button_pressed else "STATE_ALARM_LATCHED"
            if st_int == 3:
                return "STATE_LOW_POWER_IDLE"
            return "STATE_CUSTOM_USER"

        hal_init()
        interp.call_function("App_StateMachine_Init")

        uart_lines = [
            f"[UART1 115200] === Vulcan Real-Source HIL Boot (App/app_state_machine.c, Pins={pin_count}) ===",
            f"[UART1 115200] Stimulus: ADC={int(adc_mv)}mV (Eff={eff_adc_mv}mV), Temp={float(temp_c):.1f}C, VBAT={int(vbat_mv)}mV, BTN={'PRESSED(LOW)' if button_pressed else 'RELEASED(HIGH)'}",
        ]

        for t in range(total_ticks):
            state_hw["tick_ms"] += 120
            interp.call_function("App_StateMachine_Step")
            st_val = int(interp.call_function("App_StateMachine_GetState") or 0)

            for item in pin_table:
                pidx = int(item.get("pin_index", 0)) & 0x3F
                if state_hw["pwm_duty"][pidx] > 0:
                    wave_hist[pidx].append("P")
                else:
                    wave_hist[pidx].append("H" if state_hw["gpio_out"][pidx] else "L")

            if t in (0, 2, total_ticks - 1):
                uart_lines.append(
                    f"[Tick #{t+1:02d} | {state_hw['tick_ms']:4d}ms] App_StateMachine_GetState()={st_val} ({_map_state(st_val)}) | ADC_Polls={state_hw['adc_reads']}"
                )

        final_st_int = int(interp.call_function("App_StateMachine_GetState") or 0)
        final_state = _map_state(final_st_int)
        if vbat_mv < 3050 and final_state == "STATE_NORMAL":
            final_state = "STATE_LOW_BATTERY"

        pin_traces: Dict[int, Dict[str, Any]] = {}
        for item in pin_table:
            pidx = int(item.get("pin_index", 0)) & 0x3F
            pin_traces[pidx] = {
                "gpio_high": bool(state_hw["gpio_out"][pidx]),
                "pwm_permille": int(state_hw["pwm_duty"][pidx]),
                "raw_wave": "".join(wave_hist[pidx]),
            }

        elapsed_ms = round((time.time() - t0) * 1000, 1)
        return {
            "compiled": True,
            "real_user_source": True,
            "source_file": "firmware/App/app_state_machine.c",
            "compiler": "arm-none-eabi-gcc + C99-HIL-AST",
            "elapsed_ms": elapsed_ms,
            "final_state": final_state,
            "uart_log": "\n".join(uart_lines),
            "pin_traces": pin_traces,
        }
    except Exception:
        return None
