#!/usr/bin/env bash
# scripts/demo.sh — emr-field-ops 一键 smoke 脚本
#
# 用途（README「快速开始」兜底验证）：
#   1. cp qrcode.jpg（README 关注区块引用兜底）
#   2. 启动 uvicorn 后端（runs 写到独立 demo_runs/，避免污染 ./runs）
#   3. 等 /api/health ok（最多 30s）
#   4. curl /api/env/check（4 项检测全过）
#   5. curl POST /api/check/start（4 子系统 × 3 个故意触发 diff 的 case_id）
#   6. 轮询 GET /api/check/status/{run_id} 直到 done / partial_fail
#   7. WS /api/check/ws/{run_id} 收 ≥1 hit 事件
#   8. curl POST /api/tickets/confirm（聚合 hit 建工单）
#   9. curl POST /api/tickets/export（dump CSV + JSON）
#  10. 验证 audit.log ≥4 行 + hits/*.jsonl 有内容 + 工单 CSV/JSON 落盘
#  11. kill 后台 uvicorn
#
# 退出码：
#   0 = 全绿
#   非 0 = 任一步骤失败（具体错误打印到 stderr）
#
# 不假设 / 不修改真实 EMR 数据源（spec §4 测试替身纪律）。

set -euo pipefail

# -------------------- 路径与变量 --------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_DIR}"

# 使用项目内 python 3.11（pyproject.toml requires-python=">=3.11"）
PYTHON_BIN="${PYTHON_BIN:-/Users/kamini/.local/bin/python3.11}"
if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3.11 || command -v python3 || echo python3)"
fi

# 独立 demo runs 目录（避免污染 ./runs/<用户数据>）
DEMO_RUNS_DIR="${PROJECT_DIR}/runs/demo_run_$$"
mkdir -p "${DEMO_RUNS_DIR}"

# 端口选择：8080-8099 中第一个空闲端口
DEMO_PORT=""
for port in 8080 8081 8082 8083 8084 8085 8086 8087 8088 8089; do
    if ! lsof -iTCP:"${port}" -sTCP:LISTEN -P -n >/dev/null 2>&1; then
        DEMO_PORT="${port}"
        break
    fi
done
if [[ -z "${DEMO_PORT}" ]]; then
    echo "ERROR: 8080-8089 全被占用" >&2
    exit 1
fi

# 日志
LOG_DIR="${PROJECT_DIR}/logs"
mkdir -p "${LOG_DIR}"
DEMO_LOG="${LOG_DIR}/demo.log"

# qrcode 兜底
QR_SRC="${PROJECT_DIR}/../qrcode.jpg"
QR_DST="${PROJECT_DIR}/qrcode.jpg"
if [[ -f "${QR_SRC}" && ! -f "${QR_DST}" ]]; then
    cp "${QR_SRC}" "${QR_DST}" || true
fi

# 选 3 个故意触发 diff 的 case_id（与 data/samples/case_header/ 一致）
#   - DA20260000006: 缺项（缺 discharge_diagnosis_icd10）
#   - DA20260000012: 时间序冲突（discharge_date < admission_date）
#   - DA20260000018: 版本不一致（version != v1.0.0）
TRIGGER_IDS=("DA20260000006" "DA20260000012" "DA20260000018")
SUBSYSTEMS=("emr_case首页" "emr_consent" "emr_order" "emr_nursing")

# -------------------- 主流程 --------------------
log() { printf "[demo %s] %s\n" "$(date +%H:%M:%S)" "$*"; }
fail() { printf "[demo %s] ERROR: %s\n" "$(date +%H:%M:%S)" "$*" >&2; exit 1; }

# 兜底：清理可能残留的 uvicorn
pkill -f "uvicorn emr_field_ops.api.main:app --port ${DEMO_PORT}" 2>/dev/null || true
sleep 1

log "启动 uvicorn (port=${DEMO_PORT}, runs=${DEMO_RUNS_DIR})"
RUNS_DIR="${DEMO_RUNS_DIR}" \
PORT="${DEMO_PORT}" \
LOG_LEVEL=INFO \
    "${PYTHON_BIN}" -m uvicorn emr_field_ops.api.main:app \
        --host 127.0.0.1 \
        --port "${DEMO_PORT}" \
        --log-level info \
        >"${DEMO_LOG}" 2>&1 &
UVICORN_PID=$!
trap 'kill "${UVICORN_PID}" 2>/dev/null || true; wait "${UVICORN_PID}" 2>/dev/null || true' EXIT

# 等 /api/health ok（最多 30s）
log "等待 /api/health ..."
HEALTHY=""
for _ in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:${DEMO_PORT}/api/health" >/dev/null 2>&1; then
        HEALTHY=1
        break
    fi
    sleep 0.5
done
[[ -n "${HEALTHY}" ]] || fail "uvicorn 30s 内未就绪（看 ${DEMO_LOG}）"

# 1) /api/env/check
log "GET /api/env/check"
ENV_JSON="$(curl -fsS "http://127.0.0.1:${DEMO_PORT}/api/env/check")"
echo "${ENV_JSON}" | "${PYTHON_BIN}" -c '
import json, sys
d = json.loads(sys.stdin.read())
assert d.get("overall") in ("ok", "warn"), f"unexpected overall: {d.get(chr(111)+chr(118)+chr(101)+chr(114)+chr(97)+chr(108)+chr(108))}"
print("  overall =", d.get("overall"))
'

# 2) POST /api/check/start
log "POST /api/check/start (4 子系统 × 3 个 case_id)"
START_BODY="$("${PYTHON_BIN}" -c '
import json, sys
print(json.dumps({
    "subsystems": ["emr_case首页", "emr_consent", "emr_order", "emr_nursing"],
    "ids": ["DA20260000006", "DA20260000012", "DA20260000018"],
    "crawl_type": "search",
    "login_type": "sso",
    "ruleset_version": "rs-demo",
}))
')"
START_RESP="$(curl -fsS -X POST \
    -H 'Content-Type: application/json' \
    -d "${START_BODY}" \
    "http://127.0.0.1:${DEMO_PORT}/api/check/start")"
RUN_ID="$(echo "${START_RESP}" | "${PYTHON_BIN}" -c 'import json,sys; print(json.loads(sys.stdin.read())["run_id"])')"
log "  run_id = ${RUN_ID}"

# 3) 轮询 /api/check/status 直到 done / partial_fail（最多 60s）
log "等待 run 完成 ..."
FINAL_STATUS=""
for _ in $(seq 1 120); do
    STATE="$(curl -fsS "http://127.0.0.1:${DEMO_PORT}/api/check/status/${RUN_ID}" || echo '{}')"
    S="$(echo "${STATE}" | "${PYTHON_BIN}" -c 'import json,sys; print(json.loads(sys.stdin.read()).get("status",""))' 2>/dev/null || echo '')"
    if [[ "${S}" == "done" || "${S}" == "partial_fail" ]]; then
        FINAL_STATUS="${S}"
        break
    fi
    sleep 0.5
done
[[ -n "${FINAL_STATUS}" ]] || fail "run 60s 内未结束"
HITS_TOTAL="$(curl -fsS "http://127.0.0.1:${DEMO_PORT}/api/check/status/${RUN_ID}" | "${PYTHON_BIN}" -c 'import json,sys; print(json.loads(sys.stdin.read()).get("hits_total",0))')"
log "  final status = ${FINAL_STATUS}, hits_total = ${HITS_TOTAL}"
[[ "${HITS_TOTAL}" -ge 1 ]] || fail "hits_total < 1（核对器未产出命中）"

# 4) WS /api/check/ws/{run_id} 收 ≥1 hit 事件（用 python websockets）
log "WS /api/check/ws/${RUN_ID} 收 ≥1 hit"
WS_HITS="$("${PYTHON_BIN}" -c "
import asyncio, json, websockets, sys

async def main():
    url = 'ws://127.0.0.1:${DEMO_PORT}/api/check/ws/${RUN_ID}'
    hit_count = 0
    status_seen = []
    try:
        async with websockets.connect(url, open_timeout=5, close_timeout=3) as ws:
            # 收 5s 内的事件；hit 计数 ≥1 即通过
            try:
                while True:
                    msg = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    try:
                        obj = json.loads(msg)
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if obj.get('event') == 'hit':
                        hit_count += 1
                        if hit_count >= 1:
                            break
                    elif obj.get('event') == 'status':
                        status_seen.append(obj.get('status'))
            except asyncio.TimeoutError:
                pass
    except Exception as exc:
        print(f'WS_ERROR: {exc}', file=sys.stderr)
    print(hit_count)

asyncio.run(main())
")"
[[ "${WS_HITS}" -ge 1 ]] || fail "WS 未收到 hit 事件"
log "  WS 收到 ${WS_HITS} 条 hit"

# 5) /api/tickets/confirm（用有命中的 case_id，建 2 张工单 → audit.log ≥ 4 行）
log "POST /api/tickets/confirm (×2 工单)"
make_confirm_body() {
    local case_id="$1"
    local body="$("${PYTHON_BIN}" -c '
import json
print(json.dumps({
    "run_id": "PLACEHOLDER_RUN_ID",
    "case_id": "PLACEHOLDER_CASE_ID",
    "department": "呼吸内科",
    "owner_doctor_id": "D100245",
    "actor": "demo-director",
}))
')"
    body="${body//PLACEHOLDER_RUN_ID/${RUN_ID}}"
    body="${body//PLACEHOLDER_CASE_ID/${case_id}}"
    printf '%s' "${body}"
}

TICKET_ID=""
for case_id in "DA20260000006" "DA20260000012"; do
    BODY="$(make_confirm_body "${case_id}")"
    RESP="$(curl -fsS -X POST \
        -H 'Content-Type: application/json' \
        -d "${BODY}" \
        "http://127.0.0.1:${DEMO_PORT}/api/tickets/confirm")"
    TID="$(echo "${RESP}" | "${PYTHON_BIN}" -c 'import json,sys; print(json.loads(sys.stdin.read()).get("ticket_id",""))')"
    [[ -n "${TID}" ]] || fail "工单创建失败 (case_id=${case_id})"
    log "  ticket_id(${case_id}) = ${TID}"
    if [[ -z "${TICKET_ID}" ]]; then
        TICKET_ID="${TID}"
    fi
done

# 6) /api/tickets/export（CSV + JSON）
log "POST /api/tickets/export"
EXPORT_BODY="$("${PYTHON_BIN}" -c '
import json
print(json.dumps({
    "run_id": "PLACEHOLDER_RUN_ID",
    "format": "all",
    "out": "demo_tickets",
    "actor": "demo-director",
}))
')"
EXPORT_BODY="${EXPORT_BODY//PLACEHOLDER_RUN_ID/${RUN_ID}}"
EXPORT_RESP="$(curl -fsS -X POST \
    -H 'Content-Type: application/json' \
    -d "${EXPORT_BODY}" \
    "http://127.0.0.1:${DEMO_PORT}/api/tickets/export")"
log "  export 响应: ${EXPORT_RESP}"

# 7) 校验落盘
log "校验产物 ..."
AUDIT_LOG="${DEMO_RUNS_DIR}/${RUN_ID}/audit.log"
[[ -f "${AUDIT_LOG}" ]] || fail "audit.log 不存在: ${AUDIT_LOG}"
AUDIT_LINES="$(wc -l < "${AUDIT_LOG}" | tr -d ' ')"
log "  audit.log 行数 = ${AUDIT_LINES}"
[[ "${AUDIT_LINES}" -ge 4 ]] || fail "audit.log < 4 行（实际 ${AUDIT_LINES}）"

HITS_DIR="${DEMO_RUNS_DIR}/${RUN_ID}/hits"
[[ -d "${HITS_DIR}" ]] || fail "hits/ 目录不存在"
HITS_FILES="$(find "${HITS_DIR}" -name '*.jsonl' | wc -l | tr -d ' ')"
log "  hits/*.jsonl 文件数 = ${HITS_FILES}"
[[ "${HITS_FILES}" -ge 1 ]] || fail "无 hits/*.jsonl 落盘"

CSV_PATH="${DEMO_RUNS_DIR}/${RUN_ID}/demo_tickets.csv"
JSON_PATH="${DEMO_RUNS_DIR}/${RUN_ID}/demo_tickets.json"
[[ -f "${CSV_PATH}" ]] || fail "工单 CSV 不存在"
[[ -f "${JSON_PATH}" ]] || fail "工单 JSON 不存在"
CSV_BYTES="$(wc -c < "${CSV_PATH}" | tr -d ' ')"
log "  工单 CSV ${CSV_BYTES} bytes / JSON $(wc -c < "${JSON_PATH}" | tr -d ' ') bytes"

# 8) 收尾
log "关闭 uvicorn (pid=${UVICORN_PID})"
kill "${UVICORN_PID}" 2>/dev/null || true
wait "${UVICORN_PID}" 2>/dev/null || true

log "✅ demo smoke 全绿"
echo "  run_id        = ${RUN_ID}"
echo "  ticket_id     = ${TICKET_ID}"
echo "  final_status  = ${FINAL_STATUS}"
echo "  hits_total    = ${HITS_TOTAL}"
echo "  audit 行数    = ${AUDIT_LINES}"
echo "  产物目录      = ${DEMO_RUNS_DIR}/${RUN_ID}"
echo "  日志          = ${DEMO_LOG}"

exit 0
