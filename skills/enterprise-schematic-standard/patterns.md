# 🧩 企业级原理图标准电路与批注范式 (Patterns)

## Pattern 1: 外露 Type-C 快充口「物理泄放顺序」绘制范式
- **图面从左至右严格排序**：`J1 (Type-C 16P/24P) ➔ F1 (保险丝/eFuse) ➔ D_TVS (VBUS 浪涌 TVS) ➔ C_IN (高压 X7R MLCC 阵列) ➔ Q_PATH / Buck 主控`
- **CC 与 USB 信号**：`CC1`、`CC2` 独立接入 PD 协议脚（或各接独立 `5.1kΩ` 下拉），`USB_DP / USB_DM` 先经低结电容 ESD 阵列（如 `USBLC6-2SC6`）再进 MCU。

## Pattern 2: AGND / PGND / DGND 单点星形汇接范式
- 开关电源大电流回路统一归入 `PGND`，芯片模拟反馈/NTC/电流采样基准归入 `AGND`，MCU 与数字逻辑归入 `GND`。
- 在主控或电源芯片散热焊盘（`EPAD`）旁放置 `R_TIE1 (0Ω 0603)` 连接 `AGND <-> PGND`、`R_TIE2 (0Ω 0805)` 连接 `PGND <-> GND`，既保证网表电气连通无孤岛，又提醒 Layout 在单点汇接。

## Pattern 3: 面向 PCB Layout 的图面工程约束批注块 (`Layout Directives`)
- **大电流主干道**：`[Layout] VBUS_20V / VBAT_PACK 持续 5A，走线/铜皮载流按 ≥6.5A 设计，过孔阵列 ≥6 颗 0.3/0.6mm`
- **开关电源热回路**：`[Layout] Buck 输入 100nF X7R 电容与 HS/LS MOSFET 同层紧贴 (<5mm)，SW 节点铜皮面积最小化，L2 保持完整 GND 平面`
- **开尔文差分采样**：`[Layout] 5mΩ 检流电阻两端 CSP/CSN 采用内侧焊盘对称差分走线直连芯片，严禁与主功率铜皮混接`
- **受控阻抗线**：`[Layout] USB_DP / USB_DM 按 90Ω 差分阻抗控制，同层紧耦合等长误差 ≤1.2mm`
