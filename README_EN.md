# EMR Field Operations System

> Pick a case number and time window inside HIS/EMR, run an automatic field-schema audit, and stream hits (missing fields / schema mismatches / time-sequence errors / signature gaps / version inconsistencies) back to the terminal in real time; after Medical Affairs confirms, remediation tickets can be exported to the Medical Affairs ledger with one click — **never auto-edits the chart**.

The EMR Field Operations System is a field-schema reconciliation tool built for **Medical Affairs / Medical Records / Information Technology departments**: it replaces the Excel manual sampling + repeated chase-for-fixes loop with "one-click configuration → automatic reconciliation → real-time stream-back → director confirmation → ticket export". Rules, field-schema alias tables and hit evidence are all persisted for post-hoc cross-checks.

## Applicable Scenarios / Target Roles

| Role | When to use | What you get |
|------|-------------|--------------|
| Medical Affairs / QA | Monthly sampling of the front page of medical records; pre/post ICD-10 upgrade field-schema reconciliation | A hit list aggregated by subsystem/field/schema mismatch + a ticket CSV ready to paste into the ledger |
| Medical Records / Coder | Pre-archive self-check of discharge records (front-page primary diagnosis / procedure / informed-consent signature) | Hit list with field pinpoint (which row differs, against which schema) + one-click convert to remediation ticket |
| Clinical Department Director | Informed-consent expiry / signature gap sweep; order / nursing time-sequence conflict review | Hit evidence aggregated by case number; the director confirms before advancing to a ticket (no direct chart edits) |
| IT Engineer | Dry-run before changing the field-schema alias table; local stub verification during HIS/EMR interface integration | Field coverage report (which fields are missing) + alias-table validity check |
| Medical Insurance Office (indirect) | Pre-DRG grouping reconciliation of front-page primary diagnosis / procedure against the insurance edition | Hit rows classified by schema mismatch, as a draft basis for appeal materials (**no diagnostic or treatment advice**) |

> **Table discipline**: this table only lists role language + business moment + verifiable output; HL7 / ASTM / REST paths, field names, status enums, webhook parameters and the like go under "Commands / API / Configuration".

## Capability Highlights

- **One-click configuration panel**: check subsystems (front page of medical record / informed consent / orders / nursing) + time window + keywords + case number / admission number / consent number / staff ID; ID inputs are validated in real time against the in-house encoding (valid shown blue, invalid shown orange)
- **Dictionary-dispatched reconciliation engine**: 4 subsystems with 3–4 rules each, covering 5 `diff_type` values — missing field / schema mismatch / time-sequence conflict / signature gap / version inconsistency
- **Real-time hit stream-back**: WebSocket pushes hit events by `run_id`; the front-end terminal colors events by type (info / success / warning / error)
- **Deterministic hit attribution**: every hit carries `run_id` / `subsystem` / `case_id` / `field` / `actual` / `expected` / `diff_type` / `rule_id`; reruns of the same run dedupe idempotently by `run_id+case_id+field+rule_id`
- **Ticket state-machine whitelist**: `pending → confirmed/rejected → written_back`; only Medical Affairs can trigger transitions in the WebUI; the backend rejects any out-of-band writeback
- **Remediation ledger export**: CSV (UTF-8 BOM, opens directly in Excel) + JSON dual format; writes `audit.log` on export with `payload_hash` for traceability
- **Environment gate check**: before entering the panel, 4 self-checks are run (EMR field source / disk writable / port free / backend alive); failure does not block, can be explicitly skipped
- **Baseline comparison CLI**: `compare_baseline` cross-compares an Excel ledger with the current run's hits and outputs three categories of difference rows: "ledger-only / crawler-only / both"

## Quick Start

```bash
# 1. Install dependencies
cd emr-field-ops
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Frontend dependencies
cd webui && npm install && cd ..

# 2. Copy configuration
cp .env.example .env
# Modify EMR_HTTP_BASE / EMR_HTTP_TOKEN / RUNS_DIR as needed (no change needed for local desensitized samples)

# 3. Start the backend
uvicorn emr_field_ops.api.main:app --host 0.0.0.0 --port 8080

# In another terminal: start the frontend
cd webui && npm run dev

# 4. Verify
# Open http://127.0.0.1:5173 in the browser → enter environment gate check → skip / pass → configuration panel
# Or: verify backend with curl
curl -s http://127.0.0.1:8080/api/env/check | python -m json.tool

# 5. (Optional) one-click smoke script
bash scripts/demo.sh
```

> The first start runs desensitized samples according to `data/sources/field_aliases.yaml` + `data/samples/<subsystem>/*.json`, **without connecting to a real EMR**; when integrating a real HIS/EMR, change `.env` to `EMR_SOURCE=rest` and fill in `EMR_HTTP_BASE`.

## Commands / API / Configuration

### CLI Commands

Starting / stopping an audit and confirming tickets goes through WebUI / REST (see table below); the command line currently provides **two runnable modules** for **export** and **ledger comparison**:

| Command | Purpose | Key parameters |
|------|------|----------|
| `python -m emr_field_ops.export_tickets <run_id>` | Export ticket details (CSV + JSON dual format, writes `audit.log`) | `--out tickets --format csv\|json\|all`, `--runs-dir` |
| `python -m emr_field_ops.compare_baseline <run_id>` | Excel ledger vs current audit hits diff comparison | `--baseline <xlsx>`, `--out baseline_diff`, `--runs-dir` |
| `bash scripts/demo.sh` | One-click smoke: start backend → audit → collect hits via WS → confirm tickets → export | — |

> `--runs-dir` can also be supplied via the `RUNS_DIR` environment variable; the CSV output by `export_tickets` carries UTF-8 BOM and opens with a double-click in Excel.

The unified entry `python -m emr_field_ops.main <start|status|export|compare-baseline>` and the two helper commands `run-summary` / `alias-table-validate` are **placeholders, to be wired up by subsequent Phase 4 tasks**; for now please use the commands in the table above.

### REST API (Backend :8080)

| Path | Method | Description |
|------|------|------|
| `/api/env/check` | GET | 4-item environment self-check (`emr_field_source` / disk / port / backend) |
| `/api/check/start` | POST | Write `runs/<run_id>/config.json` + launch asyncio coroutine, return run_id |
| `/api/check/stop/{run_id}` | POST | Set run status to cancelled |
| `/api/check/status/{run_id}` | GET | Read `state.json` |
| `/api/check/ws/{run_id}` | WS | Push HitEvent in real time; ping/pong heartbeat 30s |
| `/api/hits/{run_id}` | GET | Hit summary (aggregated by subsystem) |
| `/api/hits/{run_id}/{subsystem}` | GET | Stream-read jsonl (first 200 rows) |
| `/api/tickets/confirm` | POST | `pending → confirmed`, write ticket + `audit.log` |
| `/api/tickets/reject` | POST | `pending → rejected` |
| `/api/tickets/export` | POST | Export CSV + JSON to `RUNS_DIR/<run_id>/export/`, return download links |

### Environment Variables (see `.env.example` for details)

| Variable | Description |
|------|------|
| `EMR_SOURCE` | `local` (default, local desensitized samples) / `rest` (HTTP shape spec) |
| `EMR_HTTP_BASE` / `EMR_HTTP_TOKEN` | Fill in when `EMR_SOURCE=rest`; **hard-coding real credentials is forbidden** |
| `RUNS_DIR` / `ARCHIVE_DIR` / `LOG_DIR` | Audit output directories |
| `FIELD_ALIASES_PATH` | Path to the field-schema alias YAML |
| `HOST` / `PORT` / `LOG_LEVEL` | Backend listen address and logging |

## Typical Scenarios

### Scenario 1: Monthly Front-Page Sampling by Medical Affairs

**Who**: Medical Affairs QA. **When**: at the beginning of each month, sampling discharged records from the previous month.

In the WebUI configuration panel, check the four subsystems "front page of medical record + informed consent + orders + nursing", paste in this month's sampled case numbers (the input field validates in real time: `DA`-prefixed inputs are valid → blue, mistakes → orange), and click "Start Audit". The terminal page streams hits back in real time by `run_id`: which record, which field, the actual value, the expected value, which rule fired. The hit-list page switches tabs by subsystem; after the QA reviews row by row and clicks "Convert to Ticket", the ticket lands in `pending`; after the department director confirms, it becomes `confirmed` and the remediation ledger CSV is exported and sent to the corresponding department.

One run of 4 subsystems × 3 case numbers produces about 8 hits; the entire process is preserved in `audit.log`, **without modifying any chart**.

### Scenario 2: Informed-Consent Signature Gap / Re-Signature Sweep

**Who**: Medical Records archive clerk. **When**: before archiving a discharged record.

Run only the "Informed Consent" subsystem for one round; the tool produces three categories of hits: missing consent number, signature status = `missing`, and **signature time later than the validity period** (suspected retroactive re-arrangement). The third category is the easiest for Excel sampling to miss — it's not "unsigned" but "signed, but the time doesn't match". The hit row carries the decision basis directly, e.g. "signature time 2027-01-01 later than validity 2026-12-31", so the archivist sends it back for re-signature without re-reading the original documents record by record.

### Scenario 3: Reconciliation Against the Existing Excel Ledger (Dry-Run Before a Schema Upgrade)

**Who**: IT / Medical Affairs. **When**: when changing the field-schema alias table, or when verifying that the tool agrees with the current manual ledger.

Run an audit first, then feed Medical Affairs' current Excel remediation ledger into the compare command:

```bash
python -m emr_field_ops.compare_baseline <run_id> --baseline medical-affairs-ledger.xlsx --out baseline_diff
```

The output is a diff-comparison CSV, each row carrying a **source column**: `both` (ledger and audit both found), `crawler_only` (tool found, ledger missed), `baseline_only` (ledger has it, tool didn't hit). `crawler_only` is the tool's incremental value; `baseline_only` is used to retroactively check whether the alias table has missing fields — check this table before changing the schema to avoid discovering missing detections after going live.

## Output Samples

The following are real products of running `bash scripts/demo.sh` (desensitized sample data: 4 subsystems × 3 case numbers → 8 hits → 2 tickets).

### Hit Events (`runs/<run_id>/hits/<subsystem>.jsonl`, one per line)

```json
{"run_id":"r-20260827-161327-6fbe42","ts":"2026-08-27T16:13:27+00:00","subsystem":"emr_case首页","case_id":"DA20260000012","field":"discharge_date","actual":"2026-08-01","expected":">= 2026-08-15","diff_type":"时间序冲突","rule_id":"首页-时间序-出院日期","severity":"high","message":"出院日期 2026-08-01 早于入院日期 2026-08-15"}
{"run_id":"r-20260827-161327-6fbe42","ts":"2026-08-27T16:13:27+00:00","subsystem":"emr_consent","case_id":"DA20260000012","field":"signed_at","actual":"2027-01-01T10:30:00","expected":"<= 2026-12-31","diff_type":"时间序冲突","rule_id":"同意书-签字缺失-签字时间","severity":"high","message":"知情同意书签字时间 2027-01-01T10:30:00 晚于有效期 2026-12-31，疑似补签重排"}
{"run_id":"r-20260827-161327-6fbe42","ts":"2026-08-27T16:13:27+00:00","subsystem":"emr_nursing","case_id":"DA20260000006","field":"temperature_value","actual":null,"expected":"非空数值体温（℃），正常区间 [34.0, 43.0]","diff_type":"缺项","rule_id":"护理-缺项-体温值","severity":"high","message":"护理记录缺少体温值 temperature_value"}
```

Every hit carries its decision basis (`message`) and rule number (`rule_id`), so it's directly traceable to which rule and what was compared.

### Ticket CSV (`export_tickets` output, UTF-8 BOM, opens directly in Excel)

```csv
ticket_id,run_id,case_id,department,owner_doctor_id,status,confirmed_by,confirmed_at,items_count,items_json
T-r-20260827-161327-6fbe42-77f94b,r-20260827-161327-6fbe42,DA20260000012,呼吸内科,D100245,confirmed,demo-director,2026-08-27T16:13:28+00:00,4,"[{""subsystem"": ""emr_case首页"", ""field"": ""discharge_date"", ""actual"": ""2026-08-01"", ""expected"": "">= 2026-08-15"", ""diff_type"": ""时间序冲突"", ""rule_id"": ""首页-时间序-出院日期"", ""severity"": ""high""}, ...]"
T-r-20260827-161327-6fbe42-b80a30,r-20260827-161327-6fbe42,DA20260000006,呼吸内科,D100245,confirmed,demo-director,2026-08-27T16:13:27+00:00,3,"[{""subsystem"": ""emr_case首页"", ""field"": ""discharge_diagnosis_icd10"", ""actual"": null, ""expected"": ""ICD-10 编码（字母 + 2 位数字 + 可选 .1-2 位小数）"", ""diff_type"": ""缺项"", ""rule_id"": ""首页-口径差-出院主诊断ICD10"", ""severity"": ""high""}, ...]"
```

One ticket = all hits under one case number (`items_count` rows); `items_json` preserves row-by-row detail for programmatic consumption; department and responsible doctor are pulled from the hit record, so Medical Affairs can dispatch directly by department.

### Audit Log (`runs/<run_id>/audit.log`, append-only)

```json
{"ts":"2026-08-27T16:13:27+00:00","actor":"api","action":"START_CHECK","run_id":"r-20260827-161327-6fbe42","payload_hash":"sha256:1d26fa15cf817892a1149f2a2da9eb1b...","payload":{"subsystems":["emr_case首页","emr_consent","emr_order","emr_nursing"],"ids_count":3}}
{"ts":"2026-08-27T16:13:27+00:00","actor":"demo-director","action":"CONFIRM_TICKET","run_id":"r-20260827-161327-6fbe42","payload_hash":"sha256:32014ce556559a44d6daef5846a87517...","payload":{"ticket_id":"T-r-20260827-161327-6fbe42-b80a30","case_id":"DA20260000006","items_count":3},"ticket_id":"T-r-20260827-161327-6fbe42-b80a30"}
{"ts":"2026-08-27T16:13:28+00:00","actor":"demo-director","action":"EXPORT_TICKET","run_id":"r-20260827-161327-6fbe42","payload_hash":"sha256:e21c919f515193c1f5dd3bab600787a8...","payload":{"format":"all","count":2,"out":"demo_tickets"}}
```

Who confirmed which ticket when, and how many were exported, all carry `payload_hash` for traceability, so during an inspection / internal audit every action can be checked row by row.

### Run Status (`runs/<run_id>/state.json`)

```json
{"run_id":"r-20260827-161327-6fbe42","status":"done","subsystems":["emr_case首页","emr_consent","emr_order","emr_nursing"],
 "total_cases":12,"hits_total":8,"failed_subsystems":[],
 "started_at":"2026-08-27T16:13:27+00:00","finished_at":"2026-08-27T16:13:27+00:00"}
```

### Interface Screenshots

| Screenshot | Description |
|------|------|
| `docs/screenshots/env_check.png` | Environment gate check: 4 self-checks (field source / disk / port / backend), with explicit skip |
| `docs/screenshots/config_panel.png` | Configuration panel: subsystem checkboxes + time window + case-number real-time validation |
| `docs/screenshots/console_terminal.png` | Real-time terminal: hits colored by type, scroll-to-bottom |
| `docs/screenshots/data_explorer.png` | Hit list: switch tabs by subsystem, convert to ticket row by row |

## Architecture & Data Flow

```mermaid
flowchart TB
  subgraph UI["WebUI · Vite + React"]
    CFG["Configuration Panel<br/>Subsystem / time window / case-number validation"]
    TERM["Real-time Terminal<br/>Hits colored by type"]
    DX["Hit List<br/>Switch tabs by subsystem"]
    ENV["Environment Gate Check"]
  end

  subgraph API["FastAPI :8080"]
    RC["/api/check<br/>start · stop · status · ws"]
    RH["/api/hits"]
    RT["/api/tickets<br/>confirm · reject · export"]
    RE["/api/env/check"]
    HUB["WebSocketHub<br/>One asyncio.Queue per subscriber"]
  end

  subgraph ENGINE["Reconciliation Engine"]
    FAC["CheckerFactory<br/>Dictionary dispatch"]
    CK["4 Checkers<br/>Front page · Consent · Orders · Nursing"]
    RULES["Rule Engine<br/>Alias table · Time sequence · Signature"]
  end

  SRC["EMRFieldSource Port<br/>LocalSampleSource / RestEMRSource"]
  EMR[("HIS / EMR")]
  HITS["runs/RUN_ID/hits/*.jsonl<br/>append-only + idempotent dedup"]
  TK["runs/RUN_ID/tickets/*.json"]
  AUD["runs/RUN_ID/audit.log<br/>append-only + payload_hash"]
  OUT["Remediation Ledger CSV + JSON"]

  CFG -->|POST start| RC
  ENV --> RE
  RC --> FAC --> CK
  CK --> RULES
  CK -->|Read fields| SRC --> EMR
  CK -->|Hit events| HITS
  CK -->|broadcast| HUB
  HUB -->|WS push| TERM
  DX -->|GET| RH --> HITS
  DX -->|Convert to ticket| RT --> TK
  RT --> AUD
  RC --> AUD
  TK -->|export| OUT
```

Key invariants:

1. **The reconciliation engine does not depend on any LLM**: every `diff_type` is determined by deterministic field rules + alias tables + time-sequence interval algorithms; the same input must produce the same hit, replayable and explainable
2. **Hit idempotency**: re-running the same `run_id + case_id + field + rule_id` lands only one row, to keep repeated audits from flooding the ledger
3. **Ticket state can only be advanced explicitly**: `pending → confirmed / rejected → written_back`, triggered only by Medical Affairs in the WebUI; the backend rejects other paths, **does not auto-edit charts**
4. **Full-chain traceability**: `START_CHECK / STOP_CHECK / CONFIRM_TICKET / REJECT_TICKET / EXPORT_TICKET` all write `audit.log`, with `payload_hash`
5. **Runtime data is not committed**: `runs/` / `logs/` are in `.gitignore`; only minimal desensitized samples ship with the repo

## Security & Compliance Boundary

This tool **does not output diagnostic or treatment advice** and **does not auto-edit any EMR chart record**:

- Hit attribution and remediation suggestions only reach the level of "which row the field schema differs on"; they do not involve judgment of clinical content
- Ticket `confirmed → written_back` can only be triggered explicitly by Medical Affairs / the director in the WebUI; the backend rejects other paths
- The remediation ledger is exported only to the runtime directory (`RUNS_DIR/<run_id>/export/`), not pushed into HIS/EMR
- Clinical-document-related fields only provide missing-field / schema-mismatch / time-sequence hints; **all remediation conclusions are manually reviewed by medical staff**

## Project Structure

```
emr-field-ops/
├── README.md / README_EN.md        # Product documentation (Chinese / English)
├── LICENSE                         # MIT
├── qrcode.jpg                      # WeChat QR code (referenced by Follow Us section)
├── pyproject.toml / requirements.txt   # Python dependencies and pytest config
├── .env.example                    # Environment variable sample (real .env not committed)
├── .gitignore                      # Excludes .env / venv / runs / logs / node_modules
│
├── emr_field_ops/                  # Python backend package
│   ├── main.py                     # CLI unified entry (placeholder, wired up by later tasks)
│   ├── factory.py                  # CheckerFactory: subsystem → checker dictionary dispatch
│   ├── state.py                    # Run / Ticket state machine + illegal-transition rejection
│   ├── audit.py                    # Append-only audit.log + payload_hash
│   ├── id_parser.py                # Case / admission / consent / staff ID parsing (mirrors front end)
│   ├── export_tickets.py           # CLI: ticket export CSV + JSON
│   ├── compare_baseline.py         # CLI: Excel ledger vs audit hits diff comparison
│   ├── sources/                    # Field data source ports
│   │   ├── base.py                 #   EMRFieldSource protocol + EMRSourceError
│   │   ├── local_sample.py         #   Local desensitized samples (default)
│   │   └── rest_emr.py             #   HTTP read-only integration spec (EMR_SOURCE=rest)
│   ├── checkers/                   # Reconciliation engine
│   │   ├── base.py                 #   AbstractChecker + JSONL persistence + idempotent dedup
│   │   ├── case_header.py          #   Front page of medical record (missing / schema diff / time seq / version)
│   │   ├── consent.py              #   Informed consent (missing / signature gap / expired re-sign)
│   │   ├── order.py                #   Orders (time seq / signature gap / schema diff)
│   │   └── nursing.py              #   Nursing records (temperature missing / time seq / signature gap)
│   ├── rules/                      # Deterministic rules (no LLM)
│   │   ├── alias_table.py          #   Field-schema alias table load + normalize
│   │   ├── time_sequence.py        #   Time-sequence interval algorithm
│   │   └── signature_check.py      #   Signature-gap / expiry determination
│   └── api/                        # FastAPI
│       ├── main.py                 #   app + CORS + lifespan
│       ├── audit_io.py             #   Audit write adapter
│       └── routers/                #   check (incl. WebSocketHub) / hits / tickets / env
│
├── webui/                          # Vite + React 18 + TypeScript
│   ├── package.json / vite.config.ts / tsconfig.json / index.html
│   └── src/
│       ├── main.tsx / App.tsx      #   Entry + four-page router
│       ├── i18n/                   #   zh-CN / en bilingual
│       ├── lib/                    #   api.ts / emrIdParser.ts / useEnvCheck.ts
│       ├── hooks/useWebSocket.ts   #   ping/pong heartbeat + reconnect
│       └── components/
│           ├── config/             #   EMRCheckConfigPanel (one-click config panel)
│           ├── console/            #   Terminal (real-time hit stream-back)
│           ├── data/               #   DataExplorer + FileCard (hit list)
│           └── env/                #   EnvironmentCheck (environment gate check)
│
├── data/
│   ├── sources/field_aliases.yaml  # Cross-subsystem field-schema alias table (+ JSON Schema)
│   └── samples/                    # 83 desensitized samples (front page / consent / orders / nursing)
│
├── tests/                          # pytest: 17 test_*.py (engine / rules / state machine / ports / API)
├── scripts/demo.sh                 # One-click smoke (end-to-end verification)
├── docs/screenshots/               # 4 interface screenshots
└── runs/                           # Runtime artifacts (hits / tickets / audit.log, not committed)
```

## License

MIT

---

## Follow Us

Scan the QR code to follow our official account for updates and community access:

![Follow Us](qrcode.jpg)