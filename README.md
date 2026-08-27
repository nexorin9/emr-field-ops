# 电子病历现场作业系统

> 在 HIS/EMR 里挑一份病案号和时间窗，按字段口径自动巡检，把命中的"缺项 / 口径差 / 时间序错 / 签字缺失 / 版本不一致"实时推回终端；医务科确认后，整改工单一键回写医务科台账，**不会自动改病历**。

电子病历（EMR）现场作业系统是一套面向**医务科 / 病案室 / 信息科**的字段口径核对工具：它把 Excel 手工抽检 + 反复催改的循环，替换成"一键配置 → 自动核对 → 实时回灌 → 主任确认 → 工单导出"。规则、字段口径别名表与命中证据全部落盘，事后可对照复查。

## 适用场景 / 目标岗位

| 岗位 | 什么时候用 | 得到什么 |
|------|------------|----------|
| 医务科 / 质控员 | 月度病案首页抽检、ICD-10 升级前后字段口径对账 | 一份按子系统/字段/口径差汇总的命中清单 + 可粘贴台账的工单 CSV |
| 病案室编码员 | 出院病案归档前自查（首页主诊断/操作/知情同意签字） | 命中清单带字段定位（哪一条差、差到哪个口径）+ 一键转整改工单 |
| 临床科室主任 | 知情同意书过期/签字缺失排查；医嘱/护理时间序冲突复查 | 命中证据按病案号聚拢，主任确认后才推进到工单（不直接动病历） |
| 信息科工程师 | 字段口径别名表改版前 dry-run；HIS/EMR 接口联调时本地替身验证 | 字段覆盖率报告（哪些字段缺失）+ 别名表合法性校验 |
| 医保办（间接） | DRG 入组前，首页主诊断/操作口径与医保版对账 | 按口径差归类的命中行，作为申诉材料草稿基础（**不输出诊疗建议**） |

> **表格纪律**：本表只写岗位口语 + 业务时刻 + 可核对产出；HL7/ASTM/REST 路径、字段名、状态枚举、webhook 参数等一律放到「命令 / API / 配置说明」。

## 能力要点

- **一键配置面板**：勾选子系统（病案首页 / 知情同意书 / 医嘱 / 护理）+ 时间窗 + 关键词 + 病案号/住院号/同意书号/工号；ID 输入框按院内编码实时校验（合法标青、不合法标橙）
- **字典派发核对引擎**：4 个子系统各自 3–4 条规则，共覆盖 5 种 diff_type——缺项 / 口径差 / 时间序冲突 / 签字缺失 / 版本不一致
- **实时命中回灌**：WebSocket 把命中事件按 run_id 推送，前端终端按事件类型上色（info / success / warning / error）
- **确定性命中归因**：每条命中带 run_id / subsystem / case_id / field / actual / expected / diff_type / rule_id；同 run 二次跑按 run_id+case_id+field+rule_id 幂等去重
- **工单状态机白名单**：pending → confirmed/rejected → written_back；只能由医务科在 WebUI 显式触发；后端拒绝任何越权回写
- **整改台账导出**：CSV（UTF-8 BOM，Excel 直开）+ JSON 双格式；导出时写 audit.log，附 payload_hash 留痕
- **环境门检测**：进入面板前先做 4 项自检（EMR 字段源 / 磁盘可写 / 端口空闲 / 后端存活），失败不阻塞、可显式跳过
- **基础方案对比 CLI**：`compare_baseline` 把 Excel 台账与本轮巡检 hits 交叉对比，输出"台账独有 / 巡检独有 / 共有"三类差异行

## 快速开始

```bash
# 1. 安装依赖
cd emr-field-ops
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 前端依赖
cd webui && npm install && cd ..

# 2. 复制配置
cp .env.example .env
# 按需修改 EMR_HTTP_BASE / EMR_HTTP_TOKEN / RUNS_DIR 等（本地脱敏样例无需修改）

# 3. 启动后端
uvicorn emr_field_ops.api.main:app --host 0.0.0.0 --port 8080

# 另开一个终端：启动前端
cd webui && npm run dev

# 4. 验证
# 浏览器打开 http://127.0.0.1:5173 → 进入环境门检测 → 跳过/通过 → 配置面板
# 或：curl 验证后端
curl -s http://127.0.0.1:8080/api/env/check | python -m json.tool

# 5. （可选）一键 smoke 脚本
bash scripts/demo.sh
```

> 第一次启动会按 `data/sources/field_aliases.yaml` + `data/samples/<subsystem>/*.json` 跑脱敏样例，**不连真实 EMR**；接入真实 HIS/EMR 时改 `.env` 的 `EMR_SOURCE=rest` 并填 `EMR_HTTP_BASE` 即可。

## 命令 / API / 配置说明

### CLI 命令

巡检的启动、停止与工单确认走 WebUI / REST（见下表）；命令行侧目前提供**导出**与**台账比对**两个可直接运行的模块：

| 命令 | 用途 | 关键参数 |
|------|------|----------|
| `python -m emr_field_ops.export_tickets <run_id>` | 导出工单明细（CSV + JSON 双格式，写 audit.log） | `--out tickets --format csv\|json\|all`、`--runs-dir` |
| `python -m emr_field_ops.compare_baseline <run_id>` | Excel 台账 vs 本轮巡检 hits 差异对照 | `--baseline <xlsx>`、`--out baseline_diff`、`--runs-dir` |
| `bash scripts/demo.sh` | 一键 smoke：起后端 → 巡检 → WS 收命中 → 确认工单 → 导出 | — |

> `--runs-dir` 亦可用环境变量 `RUNS_DIR` 注入；`export_tickets` 输出的 CSV 带 UTF-8 BOM，Excel 双击直开。

统一入口 `python -m emr_field_ops.main <start|status|export|compare-baseline>` 与 `run-summary` / `alias-table-validate` 两个辅助命令为**占位，Phase 4 后续 task 补齐**；当前请用上表命令。

### REST API（后端 :8080）

| 路径 | 方法 | 说明 |
|------|------|------|
| `/api/env/check` | GET | 4 项环境自检（emr_field_source / disk / port / backend） |
| `/api/check/start` | POST | 写 `runs/<run_id>/config.json` + 启动 asyncio 协程，返回 run_id |
| `/api/check/stop/{run_id}` | POST | 置 run 状态 cancelled |
| `/api/check/status/{run_id}` | GET | 读 state.json |
| `/api/check/ws/{run_id}` | WS | 实时推送 HitEvent；ping/pong 心跳 30s |
| `/api/hits/{run_id}` | GET | 命中摘要（按 subsystem 聚合） |
| `/api/hits/{run_id}/{subsystem}` | GET | 流式读 jsonl（前 200 行） |
| `/api/tickets/confirm` | POST | `pending → confirmed`，写 ticket + audit.log |
| `/api/tickets/reject` | POST | `pending → rejected` |
| `/api/tickets/export` | POST | 导出 CSV + JSON 到 `RUNS_DIR/<run_id>/export/`，返回下载链接 |

### 环境变量（详见 `.env.example`）

| 变量 | 说明 |
|------|------|
| `EMR_SOURCE` | `local`（默认，本地脱敏样例）/ `rest`（HTTP 形态规范） |
| `EMR_HTTP_BASE` / `EMR_HTTP_TOKEN` | 当 `EMR_SOURCE=rest` 时填写；**禁止硬编码真实凭证** |
| `RUNS_DIR` / `ARCHIVE_DIR` / `LOG_DIR` | 巡检产物目录 |
| `FIELD_ALIASES_PATH` | 字段口径别名表 YAML 位置 |
| `HOST` / `PORT` / `LOG_LEVEL` | 后端监听与日志 |

## 典型场景

### 场景一：医务科月度病案首页抽检

**谁**：医务科质控员。**什么时候**：每月初对上月出院病案做抽检。

在 WebUI 配置面板勾选「病案首页 + 知情同意书 + 医嘱 + 护理」四个子系统，粘入本月抽查的病案号（输入框会实时校验：`DA` 开头合法标青、写错标橙），点「开始巡检」。终端页按 run_id 实时回灌命中：哪一条病案的哪个字段、实际值是什么、应该是什么、命中了哪条规则。命中清单页按子系统切 Tab，质控员逐条看过后点「转工单」，工单落到 `pending`；科主任确认后变 `confirmed`，再导出整改台账 CSV 发给对应科室。

一次 4 子系统 × 3 个病案号的巡检约 8 条命中，全过程留痕在 `audit.log`，**不改动任何病历**。

### 场景二：知情同意书签字缺失 / 补签排查

**谁**：病案室归档员。**什么时候**：出院病案归档前。

只勾「知情同意书」子系统跑一轮，工具给出三类命中：同意书编号缺失、签字状态为 `missing`、以及**签字时间晚于有效期**（疑似事后补签重排）。第三类最容易被 Excel 抽检漏掉——它不是"没签"，而是签了但时间对不上。命中行直接带上"签字时间 2027-01-01 晚于有效期 2026-12-31"这样的判定依据，归档员据此退回补签，不需要再翻原始文书逐份比对。

### 场景三：与现有 Excel 台账对账（口径升级前的 dry-run）

**谁**：信息科 / 医务科。**什么时候**：字段口径别名表改版、或想验证工具与现有人工台账是否一致时。

先跑一轮巡检，再把医务科现在用的 Excel 整改台账喂给对比命令：

```bash
python -m emr_field_ops.compare_baseline <run_id> --baseline 医务科台账.xlsx --out baseline_diff
```

输出一张差异对照 CSV，每行带**来源列**：`both`（台账与巡检都发现）、`crawler_only`（工具发现、台账漏了）、`baseline_only`（台账有、工具没命中）。`crawler_only` 是本工具的增量价值，`baseline_only` 则用来反查是不是别名表少配了字段——改口径前先看这张表，避免上线后才发现漏检。

## 输出样例

以下均为 `bash scripts/demo.sh` 真实跑出的产物（脱敏样例数据，4 子系统 × 3 个病案号 → 8 条命中 → 2 张工单）。

### 命中事件（`runs/<run_id>/hits/<subsystem>.jsonl`，一行一条）

```json
{"run_id":"r-20260827-161327-6fbe42","ts":"2026-08-27T16:13:27+00:00","subsystem":"emr_case首页","case_id":"DA20260000012","field":"discharge_date","actual":"2026-08-01","expected":">= 2026-08-15","diff_type":"时间序冲突","rule_id":"首页-时间序-出院日期","severity":"high","message":"出院日期 2026-08-01 早于入院日期 2026-08-15"}
{"run_id":"r-20260827-161327-6fbe42","ts":"2026-08-27T16:13:27+00:00","subsystem":"emr_consent","case_id":"DA20260000012","field":"signed_at","actual":"2027-01-01T10:30:00","expected":"<= 2026-12-31","diff_type":"时间序冲突","rule_id":"同意书-签字缺失-签字时间","severity":"high","message":"知情同意书签字时间 2027-01-01T10:30:00 晚于有效期 2026-12-31，疑似补签重排"}
{"run_id":"r-20260827-161327-6fbe42","ts":"2026-08-27T16:13:27+00:00","subsystem":"emr_nursing","case_id":"DA20260000006","field":"temperature_value","actual":null,"expected":"非空数值体温（℃），正常区间 [34.0, 43.0]","diff_type":"缺项","rule_id":"护理-缺项-体温值","severity":"high","message":"护理记录缺少体温值 temperature_value"}
```

每条命中都自带判定依据（`message`）与规则号（`rule_id`），可直接回溯到是哪条规则、比对了什么。

### 工单 CSV（`export_tickets` 输出，UTF-8 BOM，Excel 直接打开）

```csv
ticket_id,run_id,case_id,department,owner_doctor_id,status,confirmed_by,confirmed_at,items_count,items_json
T-r-20260827-161327-6fbe42-77f94b,r-20260827-161327-6fbe42,DA20260000012,呼吸内科,D100245,confirmed,demo-director,2026-08-27T16:13:28+00:00,4,"[{""subsystem"": ""emr_case首页"", ""field"": ""discharge_date"", ""actual"": ""2026-08-01"", ""expected"": "">= 2026-08-15"", ""diff_type"": ""时间序冲突"", ""rule_id"": ""首页-时间序-出院日期"", ""severity"": ""high""}, ...]"
T-r-20260827-161327-6fbe42-b80a30,r-20260827-161327-6fbe42,DA20260000006,呼吸内科,D100245,confirmed,demo-director,2026-08-27T16:13:27+00:00,3,"[{""subsystem"": ""emr_case首页"", ""field"": ""discharge_diagnosis_icd10"", ""actual"": null, ""expected"": ""ICD-10 编码（字母 + 2 位数字 + 可选 .1-2 位小数）"", ""diff_type"": ""缺项"", ""rule_id"": ""首页-口径差-出院主诊断ICD10"", ""severity"": ""high""}, ...]"
```

一张工单 = 一个病案号下的全部命中（`items_count` 条），`items_json` 保留逐条明细供程序读取；科室与责任医师从命中记录带出，医务科可直接按科室分发。

### 审计日志（`runs/<run_id>/audit.log`，append-only）

```json
{"ts":"2026-08-27T16:13:27+00:00","actor":"api","action":"START_CHECK","run_id":"r-20260827-161327-6fbe42","payload_hash":"sha256:1d26fa15cf817892a1149f2a2da9eb1b...","payload":{"subsystems":["emr_case首页","emr_consent","emr_order","emr_nursing"],"ids_count":3}}
{"ts":"2026-08-27T16:13:27+00:00","actor":"demo-director","action":"CONFIRM_TICKET","run_id":"r-20260827-161327-6fbe42","payload_hash":"sha256:32014ce556559a44d6daef5846a87517...","payload":{"ticket_id":"T-r-20260827-161327-6fbe42-b80a30","case_id":"DA20260000006","items_count":3},"ticket_id":"T-r-20260827-161327-6fbe42-b80a30"}
{"ts":"2026-08-27T16:13:28+00:00","actor":"demo-director","action":"EXPORT_TICKET","run_id":"r-20260827-161327-6fbe42","payload_hash":"sha256:e21c919f515193c1f5dd3bab600787a8...","payload":{"format":"all","count":2,"out":"demo_tickets"}}
```

谁在什么时候确认了哪张工单、导出了几条，都带 `payload_hash` 留痕，飞检/内审时可逐条核对。

### 运行状态（`runs/<run_id>/state.json`）

```json
{"run_id":"r-20260827-161327-6fbe42","status":"done","subsystems":["emr_case首页","emr_consent","emr_order","emr_nursing"],
 "total_cases":12,"hits_total":8,"failed_subsystems":[],
 "started_at":"2026-08-27T16:13:27+00:00","finished_at":"2026-08-27T16:13:27+00:00"}
```

### 界面截图

| 截图 | 说明 |
|------|------|
| `docs/screenshots/env_check.png` | 环境门检测：4 项自检（字段源 / 磁盘 / 端口 / 后端），可显式跳过 |
| `docs/screenshots/config_panel.png` | 配置面板：子系统勾选 + 时间窗 + 病案号实时校验 |
| `docs/screenshots/console_terminal.png` | 实时终端：命中按类型上色，滚动贴底 |
| `docs/screenshots/data_explorer.png` | 命中清单：按子系统切 Tab，逐条转工单 |

## 架构与数据流

```mermaid
flowchart TB
  subgraph UI["WebUI · Vite + React"]
    CFG["配置面板<br/>子系统 / 时间窗 / 病案号校验"]
    TERM["实时终端<br/>命中按类型上色"]
    DX["命中清单<br/>按子系统切 Tab"]
    ENV["环境门检测"]
  end

  subgraph API["FastAPI :8080"]
    RC["/api/check<br/>start · stop · status · ws"]
    RH["/api/hits"]
    RT["/api/tickets<br/>confirm · reject · export"]
    RE["/api/env/check"]
    HUB["WebSocketHub<br/>每订阅者一个 asyncio.Queue"]
  end

  subgraph ENGINE["核对引擎"]
    FAC["CheckerFactory<br/>字典派发"]
    CK["4 个核对器<br/>首页 · 同意书 · 医嘱 · 护理"]
    RULES["规则引擎<br/>别名表 · 时间序 · 签字"]
  end

  SRC["EMRFieldSource 端口<br/>LocalSampleSource / RestEMRSource"]
  EMR[("HIS / EMR")]
  HITS["runs/RUN_ID/hits/*.jsonl<br/>append-only + 幂等去重"]
  TK["runs/RUN_ID/tickets/*.json"]
  AUD["runs/RUN_ID/audit.log<br/>append-only + payload_hash"]
  OUT["整改台账 CSV + JSON"]

  CFG -->|POST start| RC
  ENV --> RE
  RC --> FAC --> CK
  CK --> RULES
  CK -->|读字段| SRC --> EMR
  CK -->|命中事件| HITS
  CK -->|broadcast| HUB
  HUB -->|WS 推送| TERM
  DX -->|GET| RH --> HITS
  DX -->|转工单| RT --> TK
  RT --> AUD
  RC --> AUD
  TK -->|export| OUT
```

关键不变量：

1. **核对引擎不依赖 LLM**：所有 diff_type 由确定性字段规则 + 别名表 + 时间序区间算法判定；同样的输入必然得到同样的命中，可重放、可解释
2. **命中幂等**：同一 `run_id + case_id + field + rule_id` 重复跑只落一条，避免反复巡检把台账刷爆
3. **工单状态只能显式推进**：`pending → confirmed / rejected → written_back`，只能由医务科在 WebUI 触发；后端拒绝其他路径，**不自动改病历**
4. **全链路留痕**：`START_CHECK / STOP_CHECK / CONFIRM_TICKET / REJECT_TICKET / EXPORT_TICKET` 均写 `audit.log`，含 `payload_hash`
5. **运行数据不入仓**：`runs/` / `logs/` 在 `.gitignore` 内，只有最小脱敏样例随仓发布

## 安全与合规边界

本工具**不输出诊断或治疗建议**，**不自动改写任何 EMR 病历记录**：

- 命中归因与整改建议只到"字段口径差在哪一行"层面；不涉及诊疗内容评判
- 工单 `confirmed → written_back` 只能由医务科 / 主任在 WebUI 显式触发；后端拒绝其他路径
- 整改台账导出仅落到运行目录（`RUNS_DIR/<run_id>/export/`），不入 HIS/EMR
- 临床文书相关字段仅做缺项 / 口径差 / 时间序提示，**所有整改结论由医务人员人工复核**

## 项目结构

```
emr-field-ops/
├── README.md / README_EN.md        # 产品说明（中 / 英）
├── LICENSE                         # MIT
├── qrcode.jpg                      # 公众号关注图（README 末关注区块引用）
├── pyproject.toml / requirements.txt   # Python 依赖与 pytest 配置
├── .env.example                    # 环境变量样例（真实 .env 不入仓）
├── .gitignore                      # 排除 .env / venv / runs / logs / node_modules
│
├── emr_field_ops/                  # Python 后端包
│   ├── main.py                     # CLI 统一入口（占位，后续 task 接线）
│   ├── factory.py                  # CheckerFactory：子系统 → 核对器字典派发
│   ├── state.py                    # Run / Ticket 状态机 + 非法转移拒绝
│   ├── audit.py                    # append-only audit.log + payload_hash
│   ├── id_parser.py                # 病案号/住院号/同意书号/工号解析（与前端同构）
│   ├── export_tickets.py           # CLI：工单导出 CSV + JSON
│   ├── compare_baseline.py         # CLI：Excel 台账 vs 巡检 hits 差异对照
│   ├── sources/                    # 字段数据源端口
│   │   ├── base.py                 #   EMRFieldSource 协议 + EMRSourceError
│   │   ├── local_sample.py         #   本地脱敏样例（默认）
│   │   └── rest_emr.py             #   HTTP 只读对接规范（EMR_SOURCE=rest）
│   ├── checkers/                   # 核对引擎
│   │   ├── base.py                 #   AbstractChecker + JSONL 落盘 + 幂等去重
│   │   ├── case_header.py          #   病案首页（缺项/口径差/时间序/版本）
│   │   ├── consent.py              #   知情同意书（缺项/签字缺失/过期补签）
│   │   ├── order.py                #   医嘱（时间序/签字缺失/口径差）
│   │   └── nursing.py              #   护理记录（体温缺项/时间序/签字缺失）
│   ├── rules/                      # 确定性规则（无 LLM）
│   │   ├── alias_table.py          #   字段口径别名表加载与归一
│   │   ├── time_sequence.py        #   时间序区间算法
│   │   └── signature_check.py      #   签字缺失 / 过期判定
│   └── api/                        # FastAPI
│       ├── main.py                 #   app + CORS + lifespan
│       ├── audit_io.py             #   审计写入适配
│       └── routers/                #   check（含 WebSocketHub）/ hits / tickets / env
│
├── webui/                          # Vite + React 18 + TypeScript
│   ├── package.json / vite.config.ts / tsconfig.json / index.html
│   └── src/
│       ├── main.tsx / App.tsx      #   入口与四页路由
│       ├── i18n/                   #   zh-CN / en 双语
│       ├── lib/                    #   api.ts / emrIdParser.ts / useEnvCheck.ts
│       ├── hooks/useWebSocket.ts   #   ping/pong 心跳 + 断线重连
│       └── components/
│           ├── config/             #   EMRCheckConfigPanel（一键配置面板）
│           ├── console/            #   Terminal（实时命中回灌）
│           ├── data/               #   DataExplorer + FileCard（命中清单）
│           └── env/                #   EnvironmentCheck（环境门检测）
│
├── data/
│   ├── sources/field_aliases.yaml  # 跨子系统字段口径别名表（+ JSON Schema）
│   └── samples/                    # 83 条脱敏样例（首页/同意书/医嘱/护理）
│
├── tests/                          # pytest：17 个 test_*.py（引擎/规则/状态机/端口/API）
├── scripts/demo.sh                 # 一键 smoke（端到端验证）
├── docs/screenshots/               # 4 张界面截图
└── runs/                           # 运行期产物（hits / tickets / audit.log，不入仓）
```

## License

MIT

---

## 关注我们

欢迎扫码关注公众号，获取项目更新与交流加群：

![关注我们](qrcode.jpg)