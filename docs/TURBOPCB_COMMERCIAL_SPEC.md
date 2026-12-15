# TurboPCB 通用 AI-PCB 设计平台商用技术规格书 (Commercial Spec v1.1)

> 本文档沉淀了 TurboPCB 分支经 7 轮架构深度评审（`/grill-me`）最终确认的商用设计与工程实现基线。

## 1. 评审对齐的 7 大核心架构决策

| 维度 | 最终确认方案 | 对应代码实现 |
| :--- | :--- | :--- |
| **1. 通用电路设计与嘉立创 CLI 架构** | **分层通用电路 IR + 多轮 CLI 闭环**：不限固定 MCU 模板，先生成 `hardware/schematic_ir.json`（立创 LCSC 器件 + 引脚网表 + 阻抗网类 + ERC 预检），用户锁版后驱动 `lceda-pro invoke` / `Run API Gateway` 落图并回读验证 | `core/schematic_ir.py`, `core/jlc_eda_cli.py` |
| **2. 画好原理图后的 1~6 层自动布局布线** | **约束分区布局 + 混合自动布线 + 锁定器件保护**：严控 1 / 2 / 4 / 6 层，注入嘉立创标准叠层（`JLC7628` / `JLC3313` / `JLC06161H-3313`），尊重锁定元件，支持原生 CLI 自动布线与云端 1~6 层回退引擎 + DRC 自愈 | `core/stackup_engine.py`, `core/autorouter.py`, `core/jlc_eda_cli.py` |
| **3. 桌面安装端与嘉立创版本碎片兼容** | **Tauri 2 内置体检向导 + 双协议桥接**：V4.1.60+ 走原生 `lceda-pro` CLI (`native_cli`)；V3.x（含实测 v3.2.175）兼容官方 `Run API Gateway` 扩展 (`api_gateway`)；未安装无缝回退云端引擎 | `desktop-client/src-tauri/src/main.rs`, `frontend/src/lib/apiClient.ts` |
| **4. 1 Billion Token 计量与成本防倒挂** | **分模型加权等效 1 Billion Token + 缓存 0.2x 折扣 + 后台动态调权**：国内旗舰 1.0x~1.5x；Gemini Pro 4x~5x；Claude Sonnet 6x；Claude Opus 12x；账本同时透明记录原始 Token 与加权等效 Token，超 1B 后按 ¥8/百万等效 Token 扣超额钱包 | `core/billing_engine.py`, `core/turbopcb_db.py`, `frontend/src/views/BillingView.tsx` |
| **5. 云端部署与海内外模型高可用路由** | **国内云主节点 + 海外中转网关 + 多 Key 轮询容灾**：标准版直连 DeepSeek/Kimi/Qwen；专业版经由 `TURBOPCB_OVERSEAS_PROXY_URL` 或 OpenRouter 多 Key 池路由至 Gemini/Opus，支持 429/5xx 自动切换 | `core/model_router.py`, `core/llm_client.py`, `docker-compose.cloud.yml` |
| **6. 天博每月 5 次免费打板风控与补差价** | **已付费激活 + 全局唯一手机号绑定 + 常规免费基准 + 超规透明补差**：免费基准为 1~6 层、≤100×100mm、5 片、1oz、≤1.6mm；超出尺寸/片数/2oz/厚板实时计算透明差价或转人工核价；取消/驳回自动退还月度次数 | `core/tianbo_fab.py`, `frontend/src/views/TianboFabView.tsx` |
| **7. 渐进式生产存储与端口规范** | **SQLite WAL 零依赖开箱 + PostgreSQL/S3 抽象层**；默认使用防冲突高端口（前端 `15160` / 后端 `18960`），通过 `./start.sh` & `./stop.sh` 在 Python 3 `.venv` 中一键启停 | `core/turbopcb_db.py`, `core/storage_adapter.py`, `start.sh`, `stop.sh` |

## 2. 关键环境变量清单 (`.env`)

```bash
# 本地/云端端口（默认避开常用端口）
TURBOPCB_FRONTEND_PORT=15160
TURBOPCB_BACKEND_PORT=18960

# 标准版国内模型多 Key 池（支持逗号分隔多 Key 轮询）
DEEPSEEK_API_KEYS=sk-ds-1,sk-ds-2
MOONSHOT_API_KEYS=sk-kimi-1
DASHSCOPE_API_KEYS=sk-qwen-1

# 专业版海外顶级模型（推荐优先配置私有海外中转或 OpenRouter 多 Key 池）
TURBOPCB_OVERSEAS_PROXY_URL=https://overseas-gateway.example.com/v1
TURBOPCB_OVERSEAS_PROXY_KEY=sk-proxy-1
OPENROUTER_API_KEYS=sk-or-1,sk-or-2
GEMINI_API_KEYS=AIza...
ANTHROPIC_API_KEYS=sk-ant-...

# 支付与天博科技工厂 ERP Webhook 适配器
TURBOPCB_PAYMENT_WEBHOOK_SECRET=replace-with-hmac-secret
TIANBO_FAB_WEBHOOK_URL=
TIANBO_FAB_WEBHOOK_SECRET=

# 渐进式云存储（默认 local，集群扩容时切换 s3）
TURBOPCB_STORAGE_BACKEND=local
TURBOPCB_S3_ENDPOINT=
TURBOPCB_S3_BUCKET=turbopcb-artifacts
```
