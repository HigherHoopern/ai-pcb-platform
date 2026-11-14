# Smart-Env-Alarm-01 软硬件联合全案协同设计交付报告 (Full Co-Design Delivery Report)

- **项目名称**：`Smart-Env-Alarm-01`（智能温湿度及烟雾环境报警器）
- **目标工作区**：`/Users/zhenxian/Documents/XXG/Xter/projects/ai-pcb-platform/workspaces/smart-env-alarm-01`
- **主控芯片**：`STM32G030F6P6` (`TSSOP-20`, ARM Cortex-M0+ @ 64MHz max / 16MHz HSI16, 32KB Flash, 8KB SRAM)
- **机械与叠层规范**：`65.0 × 45.0 mm`，板厚 `1.2 mm`，`2 层板 (FR-4)`，四角圆弧倒角 `R3.0 mm`，表面工艺 `ENIG（沉金）`
- **供电拓扑**：`USB Type-C 5V DC`（耐压 `4.5V ~ 6.0V`）→ `500mA PPTC` 自恢复保险丝 + `USBLC6-2SC6` TVS + `SSM3J328R` P-MOS 防反接 → `ME6211C33` 超低静态功耗 LDO 线性降压输出 `+3.3V`
- **设计工具与编译器**：`KiCad 10.0.6` (`kicad-cli` / `pcbnew`) + `arm-none-eabi-gcc 16.2.0` (`C99`, `-Wall -Wextra -Werror`)

---

## 1. 单一事实源 (SSOT) 闭环一致性核验

全案严格遵循锁定的需求模型 [`spec.json`](../spec.json)、引脚分配表 [`pinout.json`](../pinout.json) 与自动生成的 C 头文件 [`firmware/Drivers/bsp_pinout.h`](../firmware/Drivers/bsp_pinout.h)（**零手工修改**），实现原理图符号、PCB 物理网络与底层寄存器驱动的 100% 映射闭环：

| 序号 | MCU 引脚 (`TSSOP-20` 物理脚号) | SSOT 网络名 (`net_name`) | SSOT 功能定义 | 硬件电路拓扑 | 固件驱动绑定宏 (`bsp_pinout.h`) |
| :---: | :--- | :--- | :--- | :--- | :--- |
| 1 | `PA0` (Pin 7) | `MQ2_AO` | `ADC_IN0` | `MQ-2` 5V 模拟输出经 `R1(10kΩ)/R15(20kΩ)` 2/3 分压限幅 + `C5(100nF)` RC 抗混叠滤波 | `PIN_MQ2_AO_*` (`ADC1` CH0 12-bit + 16x 硬件过采样) |
| 2 | `PA1` (Pin 8) | `MQ2_DO` | `EXTI1` | `MQ-2` 板载 `LM393` 比较器输出 + `R16(10kΩ)` 上拉至 `+3V3` + `R2(1kΩ)` 限流保护 | `PIN_MQ2_DO_*` (`EXTI0_1_IRQHandler` 下降沿唤醒/触发) |
| 3 | `PA2` (Pin 9) | `BUZZER_PWM` | `TIM2_CH3 (PWM)`* | 驱动 `Q2(2N7002)` N-MOS 低端开关 + `R3(10kΩ)` 栅极下拉 + `D1(1N4148WS)` 续流 + `BZ1` 2.7kHz 无源蜂鸣器 | `PIN_BUZZER_PWM_*` (`TIM14` 27.027kHz 硬件中断原子操作 `BSRR` 合成 2.70kHz PWM) |
| 4 | `PA3` (Pin 10) | `LED_RUN` | `GPIO_OUT` | 串联 `R4(1kΩ)` 驱动绿色指示灯 `D_RUN` | `PIN_LED_RUN_*` (正常态每 2000ms 慢闪心跳) |
| 5 | `PA4` (Pin 11) | `LED_ALARM` | `GPIO_OUT` | 串联 `R5(1kΩ)` 驱动红色报警灯 `D_ALM` | `PIN_LED_ALARM_*` (报警态 5Hz 高亮快闪) |
| 6 | `PA5` (Pin 12) | `KEY1` | `GPIO_IN (EXTI)` | 轻触按键 `SW1` + `R6(10kΩ)` 上拉 + `C6(100nF)` RC 硬件消抖 | `PIN_KEY1_*` (短按 60s 消音 / 长按 3s 基准校准 / `EXTI` 唤醒) |
| 7 | `PA6` (Pin 13) | `KEY2` | `GPIO_IN (EXTI)` | 轻触按键 `SW2` + `R7(10kΩ)` 上拉 + `C7(100nF)` RC 硬件消抖 | `PIN_KEY2_*` (短按 OLED 翻页 / 长按 2s 声光自检 / `EXTI` 唤醒) |
| 8 | `PB8` (Pin 1) | `I2C1_SCL` | `I2C1_SCL` | `R8(4.7kΩ)` 上拉，并联挂载 `U3(SHT30-DIS)` 与 `J_OLED(SSD1306)` | `PIN_I2C1_SCL_*` (`AF6` 开漏输出，100kHz 标准模式 + 9 时钟总线恢复) |
| 9 | `PB9` (Pin 2) | `I2C1_SDA` | `I2C1_SDA` | `R9(4.7kΩ)` 上拉，并联挂载 `U3(SHT30-DIS)` 与 `J_OLED(SSD1306)` | `PIN_I2C1_SDA_*` (`AF6` 开漏输出，共享 I2C1 总线：`0x44` & `0x3C`) |
| 10 | `PA13` (Pin 18) | `SWDIO` | `SWDIO` | 直连 `J_SWD` 4-Pin 调试排针 (`+3V3 / SWDIO / SWCLK / GND`) | `PIN_SWDIO_*` (保留默认 `AF0` SWD 调试复用) |
| 11 | `PA14` (Pin 19) | `SWCLK` | `SWCLK` | 直连 `J_SWD`；物理与 `PA14-BOOT0` 复用脚经 `R13(1kΩ)` 隔离接入 `BOOT0` 网络 | `PIN_SWCLK_*` (保留默认 `AF0` SWD 时钟复用) |
| 12 | `BOOT0` (Pin 19 复用) | `BOOT0` | `BOOT0` | `R14(10kΩ)` 可靠下拉至 `GND`，确保上电默认从主 Flash 启动 | `PIN_BOOT0_*` (硬件确定性下拉配置) |

> **关键芯片勘误与软硬件协同修正说明（`PA2 / BUZZER_PWM`）**：
> 在核查 ST 官方 `STM32G030F6P6` 数据手册与 KiCad 符号库时确认：`STM32G030` 超值系列（Value Line）相比 `STM32G031` 裁剪了硬件 `TIM2` 外设，`PA2` 引脚无硬件 `TIMx_CHy` 复用通道。为在不改动锁定的 `pinout.json` 与 `bsp_pinout.h` 前提下输出精准 `2.70 kHz` 谐振方波，固件在 `Drivers/bsp_hal.c` 中启用芯片内置硬件定时器 `TIM14` 运行于 `27.027 kHz`（`PSC=0, ARR=591 @ 16MHz`），在 `TIM14_IRQHandler` 中以 10 步分频相位累加器对 `GPIOA->BSRR` 执行单周期原子置位/复位，实现零抖动、占空比可调（报警 50%、预警 20%）的 `2.7027 kHz` 硬件级 PWM 驱动。

---

## 2. 硬件原理图与双层 PCB 工程设计详情

### 2.1 原理图模块化设计 (`hardware/Smart-Env-Alarm-01.kicad_sch`)
共包含 **47 个元器件符号实例**（含 4 颗 M2.5 金属化安装孔 `H1~H4`），划分为六大功能域：
1. **USB-C 输入三级电源防护与 LDO 稳压**：`J1` (`HRO TYPE-C-31-M-17`, `CC1/CC2` 各配 `5.1kΩ` `R10/R11` 诱骗默认 5V) → `F1` (`500mA` 0805 PPTC 过流保护) → `D_TVS` (`USBLC6-2SC6` ESD/浪涌钳位) → `Q1` (`SSM3J328R` 低导通内阻 P-MOS 防反接电路，零二极管压降损耗) → `U2` (`ME6211C33M5G` SOT-23-5 LDO，配 `10μF` 输入/输出陶瓷电容 `C_IN/C_OUT` 与 `100nF` 高频去耦)。
2. **STM32G030F6P6 最小系统与 SWD 接口**：`VDD/VDDA` 紧邻配置 `C_DEC` + `C1` 双 `100nF` 退耦电容；`NRST` 配置 `R12(10kΩ)` 上拉与 `C2(100nF)` 滤波；`PA14-BOOT0` 经 `R13(1kΩ)` 接 `R14(10kΩ)` 下拉至 `GND`，兼顾上电 `BOOT0=0` 采样与运行态 `SWCLK` 高速翻转完整性。
3. **双传感器温场隔离与电平匹配**：
   - `MQ-2` 气敏传感器加热丝功耗约 `800mW`（由防反接后 `+5V` 直接供电，避免加重 `3.3V` LDO 热负担）。其 `AO` 输出最高可达 `5V`，通过 `R1(10kΩ)` 与 `R15(20kΩ)` 构成分压比 `2/3` 的限幅网络，确保 `PA0` (`ADC_IN0`) 输入电压严格不超过 `3.3V`，并在固件端乘以 `3/2` 还原真实传感器毫伏值。
   - `SHT30-DIS` (`U3`, `DFN-8 2.5×2.5mm`) 采用 `ADDR` 接地配置（I2C 地址 `0x44`），就近布置 `C3(100nF)` 退耦电容。
4. **声光报警与人机交互**：`Q2(2N7002)` 低端驱动 `12×9.5mm` `2.7kHz` 无源电磁蜂鸣器 `BZ1`（`+5V` 供电提高声压级），并联 `D1(1N4148WS)` 吸收关断反电动势；`J_OLED` 支持标准 0.96" `SSD1306` (`0x3C`) 模块；双按键 `SW1/SW2` 均配备硬件 `10kΩ + 100nF` RC 消抖网络。
5. **BOM 覆写规则严格落实**：严格按照 `spec.json` 中 `bom_overrides` 锁定 JLCPCB 基础库料号：`U1` → `C529331` (`STM32G030F6P6`, Basic)，`R3` → `C25804` (`10kΩ 0603`, Basic)。

### 2.2 双层 PCB 布局、热隔离槽、45° 布线与法拉第屏蔽笼 (`hardware/Smart-Env-Alarm-01.kicad_pcb`)
- **板框与安装孔**：精确 `65.0 × 45.0 mm` 闭合外框，四角 `R3.0 mm` 圆弧倒角；四角距板边 `3.5 mm` 处对称布置 4 颗 `Ø2.5 mm` 金属化接地安装孔（`Ø4.5 mm` 焊盘与阻焊开窗，周围留足安全净空）。
- **物理分区与开槽热隔离 (Thermal Isolation Slots)**：
  - **左上高热气敏区**：放置 `J_MQ2`，在其右侧与下侧加工 2 条 `1.2 mm` 宽 `Edge.Cuts` 镂空隔热槽，阻断加热器热量向主板传导。
  - **右下远端低温传感岛**：将高精度温湿度芯片 `U3 (SHT30-DIS)` 置于距 `J_MQ2` 超过 `51 mm` 的右下边缘独立传感岛内，并在其左侧加工长 `11.6 mm` 的纵向 `Edge.Cuts` 隔热铣槽，彻底消除板载发热源（`MQ-2` 与 `LDO`）对环境温湿度测量的热蠕变干扰。
- **100% 纯 45° 平滑走线（零锐角酸角）**：
  - 全板共 **488 段** 铜皮走线，其中非 45° 整数倍走线为 **0 段**（全部严格落于 `0° / 45° / 90° / 135°` 八向平滑斜角轨迹），彻底杜绝锐角酸角（Acid Traps）。
  - 电源主干线宽 `0.50 mm`，常规信号线宽 `0.25 mm`，`DFN-8` (`0.5mm` 间距) 扇出局部平滑缩颈至 `0.20 mm`。
- **环板接地法拉第屏蔽笼 (Ground Faraday Shielding Cage) 与双面覆铜**：
  - 正反两面（`F.Cu` & `B.Cu`）均铺设低阻抗完整 `GND` 覆铜平面。
  - 沿板框内缩 `1.2 mm` 环绕布置 **58 颗** 法拉第屏蔽接地过孔（`0.60 mm / 0.30 mm`），配合器件就近回流过孔及板内阵列缝合过孔，全板共计 **149 颗过孔（其中 `GND` 屏蔽与缝合过孔 122 颗）**，显著抑制 ESD 耦合与开关噪声辐射。

---

## 3. KiCad 10 ERC / DRC 校验与打样制造产物清单

### 3.1 自动化规则校验结果（零违规通过）
- **原理图电气规则检查 (ERC)**：
  - 执行命令：`kicad-cli sch erc --severity-all --exit-code-violations --format json -o hardware/out/erc.json hardware/Smart-Env-Alarm-01.kicad_sch`
  - 校验结果：**`violations: []`（0 错误，0 警告，退出码 0）**，详见 [`hardware/out/erc.json`](../hardware/out/erc.json)。
- **PCB 设计规则与原理图一致性检查 (DRC + Schematic Parity)**：
  - 执行命令：`kicad-cli pcb drc --refill-zones --save-board --schematic-parity --severity-all --exit-code-violations --format json -o hardware/out/drc.json hardware/Smart-Env-Alarm-01.kicad_pcb`
  - 校验结果：**`violations: []`（0 错误，0 警告，0 豁免），`unconnected_items: []`（0 未连接飞线），`schematic_parity: []`（0 原理图网表差异）**，详见 [`hardware/out/drc.json`](../hardware/out/drc.json)。

### 3.2 导出打样与可视化产物清单 (`hardware/out/`)
| 类别 | 文件路径 | 说明 |
| :--- | :--- | :--- |
| **原理图源文件** | [`hardware/Smart-Env-Alarm-01.kicad_sch`](../hardware/Smart-Env-Alarm-01.kicad_sch) | KiCad 10 完整工程原理图 |
| **PCB 源文件** | [`hardware/Smart-Env-Alarm-01.kicad_pcb`](../hardware/Smart-Env-Alarm-01.kicad_pcb) | KiCad 10 双层 PCB 版图（含法拉第笼与隔热铣槽） |
| **JLCPCB Gerber 压缩包** | [`hardware/out/Smart-Env-Alarm-01_JLCPCB_Gerber.zip`](../hardware/out/Smart-Env-Alarm-01_JLCPCB_Gerber.zip) | 含正反铜层、阻焊、助焊、丝印、`Edge.Cuts` 及 `PTH/NPTH` Excellon 钻孔文件 |
| **钻孔统计报告** | [`hardware/out/drill-report.txt`](../hardware/out/drill-report.txt) | 孔径分类与金属化/非金属化孔位统计 |
| **JLCPCB SMT 物料清单** | [`hardware/out/Smart-Env-Alarm-01_JLC_BOM.csv`](../hardware/out/Smart-Env-Alarm-01_JLC_BOM.csv) | 含 LCSC 料号与 `Basic/Extended` 库标记（已合并 `bom_overrides`） |
| **JLCPCB SMT 贴片坐标** | [`hardware/out/Smart-Env-Alarm-01_JLC_CPL.csv`](../hardware/out/Smart-Env-Alarm-01_JLC_CPL.csv) | 标准 `Mid X / Mid Y / Layer / Rotation` 贴装文件 |
| **2D 矢量图** | [`hardware/out/render_2d_sch.svg`](../hardware/out/render_2d_sch.svg) / [`render_2d_pcb.svg`](../hardware/out/render_2d_pcb.svg) | 原理图与 PCB 2D 高清矢量图 |
| **3D 渲染预览图** | [`hardware/out/render_3d_top.png`](../hardware/out/render_3d_top.png) / [`render_3d_bottom.png`](../hardware/out/render_3d_bottom.png) | 正反面 ENIG 沉金黑油 3D 渲染图（已人工目视核验封装、丝印与开槽） |
| **全量交付归档包** | [`hardware/out/Smart-Env-Alarm-01_Full_Release_Bundle.zip`](../hardware/out/Smart-Env-Alarm-01_Full_Release_Bundle.zip) | 汇总硬件打样包、3D 渲染图与固件编译产物 `.hex/.bin/.elf` |

---

## 4. STM32G030F6P6 纯 C 固件架构与编译校验

### 4.1 固件分层目录与核心模块 (`firmware/`)
固件采用**零第三方臃肿库依赖的纯 C99 寄存器级裸机架构**，直接 `#include "bsp_pinout.h"`，杜绝任何硬编码引脚字面量：

1. **芯片内核与启动层 (`firmware/Core/`)**
   - [`stm32g030xx_minimal.h`](../firmware/Core/stm32g030xx_minimal.h)：精准定义 `STM32G030` 寄存器映射（`RCC`, `GPIOA/B`, `EXTI`, `ADC1`, `TIM14`, `I2C1`, `PWR`, `SCB`, `SysTick`, `NVIC`），并内置 `HOST_UNIT_TEST` 虚拟寄存器桩支持宿主机仿真测试。
   - [`startup_minimal.c`](../firmware/Core/startup_minimal.c)：Cortex-M0+ 中断向量表（挂载 `SysTick_Handler`, `EXTI0_1_IRQHandler`, `EXTI4_15_IRQHandler`, `TIM14_IRQHandler`）、`.data/.bss` 初始化及独立环境 `memset`/`memcpy` 实现。
2. **板级硬件抽象与外设驱动层 (`firmware/Drivers/`)**
   - [`bsp_pinout.h`](../firmware/Drivers/bsp_pinout.h)：**SSOT 自动生成头文件（未做任何改动）**。
   - [`bsp_hal.c`](../firmware/Drivers/bsp_hal.c) / [`bsp_hal.h`](../firmware/Drivers/bsp_hal.h)：完成 12 个 SSOT 引脚模式初始化、启动时 `g_bsp_pinout_table` 表项完整性自检、`ADC1` 内部校准与 16x 硬件过采样（含 `×3/2` 硬件分压比还原）、`TIM14` `27.027kHz` 中断合成 `2.70kHz` 蜂鸣器 PWM、`I2C1` `100kHz` 主机通信（含总线死锁 9 时钟脉冲恢复机制）、`EXTI` 边沿唤醒与 `Sleep / Stop 1` 低功耗模式切换。
   - [`drv_sht30.c`](../firmware/Drivers/drv_sht30.c) / [`drv_sht30.h`](../firmware/Drivers/drv_sht30.h)：`SHT30-DIS` (`0x44`) 非阻塞单次高重复性采集（命令 `0x2400`，`18ms` 异步等待），内置多项式 `0x31` `CRC-8` 帧完整性校验与定点 `0.1°C` / `0.1%RH` 换算。
   - [`drv_mq2.c`](../firmware/Drivers/drv_mq2.c) / [`drv_mq2.h`](../firmware/Drivers/drv_mq2.h)：`5 点中值滤波（剔除脉冲毛刺）+ IIR 指数滑动平均滤波（α=0.25）` 双级信号调理；支持洁净空气动态基准校准、预警/报警双级滞回比较、连续超限防抖确认及 `LM393` 硬件 `EXTI1` 数字比较器融合判据，彻底消除单次噪声误报。
   - [`drv_key.c`](../firmware/Drivers/drv_key.c) / [`drv_key.h`](../firmware/Drivers/drv_key.h)：`20ms` 非阻塞状态机消抖，精准识别 `KEY1`（短按消音 / 长按 `3000ms` 校准烟雾基准）与 `KEY2`（短按翻页 / 长按 `2000ms` 声光自检）。
   - [`drv_ssd1306.c`](../firmware/Drivers/drv_ssd1306.c) / [`drv_ssd1306.h`](../firmware/Drivers/drv_ssd1306.h)：零帧缓冲（0 字节 SRAM 显存占用）`128×64` OLED 驱动，支持 3 页状态仪表盘实时刷新及待机关闭电荷泵（`0x8D 0x10 + 0xAE`，静态电流 `< 10μA`）。
3. **非阻塞协同应用状态机 (`firmware/App/`)**
   - [`app_state_machine.c`](../firmware/App/app_state_machine.c) / [`app_state_machine.h`](../firmware/App/app_state_machine.h)：实现 8 状态主控状态机：
     - `APP_STATE_BOOT_CHECK`（上电外设握手与 150ms 提示音）
     - `APP_STATE_NORMAL_RUN`（绿灯每 2s 慢闪，实时监测温湿度与烟雾）
     - `APP_STATE_PRE_WARNING`（轻度超限间歇提示，防误惊扰）
     - `APP_STATE_ALARM_ACTIVE`（烟雾 `≥ +1300mV` 或温度 `≥ 55.0°C` 或湿度 `≥ 85.0%RH`：红灯 5Hz 快闪 + 2.7kHz 急促蜂鸣报警 + 强制唤醒点亮屏幕）
     - `APP_STATE_ALARM_MUTED`（报警态短按 `KEY1` 进入 60s 临时静音，红灯维持闪烁警示，60s 后若险情未解除自动恢复鸣叫）
     - `APP_STATE_CALIBRATING`（长按 `KEY1` 3s 重采样洁净空气基准）
     - `APP_STATE_SELF_TEST`（长按 `KEY2` 2s 全量检验红绿 LED、2.7kHz 蜂鸣器、传感器在线状态与屏幕显示）
     - `APP_STATE_LOW_POWER_IDLE`（连续 `120s` 无按键且环境正常时自动关断 OLED 电荷泵并使 MCU 进入低功耗休眠，任意按键 `EXTI` 或 `MQ2_DO` 下降沿中断毫秒级即时唤醒）。

### 4.2 ARM-GCC 交叉编译校验与资源占用统计
通过 [`firmware/build.sh`](../firmware/build.sh) 调用 `arm-none-eabi-gcc`（开启 `-mcpu=cortex-m0plus -mthumb -std=c99 -ffreestanding -Os -Wall -Wextra -Werror` 严格模式）完成全量构建：

- **编译状态**：**0 Errors, 0 Warnings**
- **固件输出文件**：
  - [`firmware/build/Smart_Env_Alarm_01.elf`](../firmware/build/Smart_Env_Alarm_01.elf)
  - [`firmware/build/Smart_Env_Alarm_01.hex`](../firmware/build/Smart_Env_Alarm_01.hex)
  - [`firmware/build/Smart_Env_Alarm_01.bin`](../firmware/build/Smart_Env_Alarm_01.bin)
  - [`firmware/build/Smart_Env_Alarm_01.map`](../firmware/build/Smart_Env_Alarm_01.map)
- **存储资源占用（`arm-none-eabi-size` 实测）**：
  - **Flash 占用 (`.text + .data`)**：`7,508 Bytes / 32,768 Bytes`（**仅占 22.91%**，预留超过 77% 升级裕量）
  - **SRAM 占用 (`.data + .bss`)**：`132 Bytes / 8,192 Bytes`（**仅占 1.61%**，栈空间充裕安全）

---

## 5. 最终交付验收结论

| 验收维度 | 目标指标 | 实测结果 | 状态 |
| :--- | :--- | :--- | :---: |
| **SSOT 引脚闭环一致性** | 12 引脚零篡改直引 `bsp_pinout.h` | 原理图 / PCB / 固件 12 引脚 100% 一致，`bsp_pinout.h` 零修改 | **PASS** |
| **机械尺寸与工艺约束** | `65.0×45.0×1.2mm`, 2层, R3倒角, ENIG, 4×M2.5孔 | 板框尺寸、R3 圆角、4 颗定位孔与 3 条隔热铣槽精准实现 | **PASS** |
| **45° 布线与法拉第屏蔽笼** | 平滑 45° 走线 + 环板接地屏蔽过孔笼 | 488 段走线 0 段非 45°；58 颗环板法拉第过孔 + 122 颗总 GND 过孔 | **PASS** |
| **KiCad 10 ERC / DRC** | 0 违规 | ERC `0` 违规；DRC `0` 错误 / `0` 警告 / `0` 飞线 / `0` 网表差异 | **PASS** |
| **制造打样包导出** | Gerber + Drill + BOM + CPL + 2D/3D 渲染 | 已完整生成并打包于 `hardware/out/` | **PASS** |
| **纯 C 固件编译校验** | `arm-none-eabi-gcc` `-Werror` 通过 | `0` 错误 `0` 警告，Flash 占用 `22.91%`，SRAM 占用 `1.61%` | **PASS** |
