"""tests.test_api_smoke — FastAPI 后端端到端 smoke 测试（T8）

覆盖：
  - /api/env/check 返回 ok（emr_field_source + disk + port_8080）
  - /api/check/start 写入 runs/<run_id>/config.json + 启动协程
  - 协程跑完 → state.json status=done + hits/*.jsonl 有命中
  - /api/tickets/confirm 新建工单 + audit.log 行数 +1
  - 工单非法状态转移返回 422
  - /api/tickets/export 产出 CSV + JSON

实现要点：
  - 后台核对协程在 asyncio loop 中跑；TestClient 是同步 API，
    不会在两次请求间驱动后台任务。改用 httpx AsyncClient + ASGITransport。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

# httpx ASGI transport：用于真异步客户端
httpx = pytest.importorskip("httpx")
from httpx import ASGITransport, AsyncClient

fastapi = pytest.importorskip("fastapi")


# ---------------------------------------------------------------------------
# 测试夹具：用临时 RUNS_DIR + LocalSampleSource
# ---------------------------------------------------------------------------


@pytest.fixture()
def temp_runs_dir(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    runs.mkdir()
    return runs


@pytest.fixture()
async def async_client(temp_runs_dir: Path, monkeypatch):
    """构造 httpx AsyncClient + ASGITransport（让后台 asyncio 任务能跑）"""
    monkeypatch.setenv("RUNS_DIR", str(temp_runs_dir))
    from emr_field_ops.api.main import create_app

    app = create_app(runs_dir=temp_runs_dir)
    transport = ASGITransport(app=app)
    # lifespan 由 httpx 的 AsyncClient 通过 `transport.app` 启动；
    # 但 ASGITransport 默认不触发 lifespan；用 lifespan_context 包裹
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


def _pick_existing_case_ids(runs_dir: Path, count: int = 1) -> List[str]:
    """从 data/samples/case_header 取真实存在的 case_id（混合 happy + diff 用例）"""
    samples = Path(__file__).resolve().parent.parent / "data" / "samples" / "case_header"
    if not samples.exists():
        return []
    ids = sorted(p.stem for p in samples.glob("*.json"))
    return ids[:count]


def _pick_diff_triggering_case_ids(runs_dir: Path, count: int = 3) -> List[str]:
    """挑选**会触发 diff** 的 case_id（用于验证 hits 落盘 + 工单流程）"""
    samples = Path(__file__).resolve().parent.parent / "data" / "samples" / "case_header"
    if not samples.exists():
        return []
    diff_ids = [
        "DA20260000006",  # missing_icd
        "DA20260000008",  # missing_admission_date
        "DA20260000009",  # icd_diff Z0000 vs Z00.00
        "DA20260000011",  # time_seq
        "DA20260000012",  # time_seq
        "DA20260000014",  # time_seq
        "DA20260000018",  # version diff
        "DA20260000019",  # version diff
        "DA20260000020",  # version None
    ]
    found = [cid for cid in diff_ids if (samples / f"{cid}.json").exists()]
    return found[:count]


async def _wait_for_completion(
    runs_dir: Path, run_id: str, deadline_s: float = 30.0
) -> Dict[str, Any]:
    """轮询 state.json 直到 status=done/partial_fail 或超时"""
    state_path = runs_dir / run_id / "state.json"
    deadline = deadline_s
    elapsed = 0.0
    interval = 0.1
    while elapsed < deadline:
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if state.get("status") in ("done", "partial_fail", "cancelled"):
                return state
        await asyncio.sleep(interval)
        elapsed += interval
    raise AssertionError(
        f"run {run_id} 未在 {deadline_s}s 内完成（最终 state: {state_path.read_text() if state_path.exists() else 'no state.json'}）"
    )


async def _wait_for_hits(runs_dir: Path, run_id: str, deadline_s: float = 30.0) -> Path:
    """轮询 hits dir 直到有 *.jsonl 或超时"""
    hits_dir = runs_dir / run_id / "hits"
    elapsed = 0.0
    interval = 0.1
    while elapsed < deadline_s:
        if hits_dir.exists() and any(hits_dir.glob("*.jsonl")):
            return hits_dir
        await asyncio.sleep(interval)
        elapsed += interval
    raise AssertionError(f"run {run_id} 在 {deadline_s}s 内未生成 hits 文件")


# ---------------------------------------------------------------------------
# 1) /api/env/check
# ---------------------------------------------------------------------------


async def test_env_check_returns_overall_ok(async_client, temp_runs_dir: Path):
    resp = await async_client.get("/api/env/check")
    assert resp.status_code == 200
    body = resp.json()
    assert body["overall"] in ("ok", "warn")
    assert "emr_field_source" in body
    assert "disk" in body
    assert "port_8080" in body
    # LocalSampleSource 默认 ok
    assert body["emr_field_source"]["emr_field_source"] == "ok"
    assert body["disk"]["disk"] == "ok"


async def test_root_endpoint_lists_endpoints(async_client):
    resp = await async_client.get("/")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "emr-field-ops"
    assert "/api/check/start" in body["endpoints"]
    assert "/api/tickets/confirm" in body["endpoints"]
    assert "/api/env/check" in body["endpoints"]


# ---------------------------------------------------------------------------
# 2) /api/check/start + /api/check/status
# ---------------------------------------------------------------------------


async def test_check_start_writes_config_and_state(async_client, temp_runs_dir: Path):
    case_ids = _pick_existing_case_ids(temp_runs_dir)
    if not case_ids:
        pytest.skip("data/samples/case_header 下无样例")
    payload = {
        "run_id": "r-test-start-001",
        "subsystems": ["emr_case首页"],
        "ids": case_ids,
    }
    resp = await async_client.post("/api/check/start", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["run_id"] == "r-test-start-001"
    assert body["status"] == "pending"

    # config.json + state.json 都已落盘
    cfg = temp_runs_dir / "r-test-start-001" / "config.json"
    state = temp_runs_dir / "r-test-start-001" / "state.json"
    assert cfg.exists()
    assert state.exists()


async def test_check_start_rejects_unknown_subsystem(async_client):
    resp = await async_client.post(
        "/api/check/start",
        json={"subsystems": ["emr_unknown"], "ids": ["DA00000000001"]},
    )
    assert resp.status_code == 422


async def test_check_start_rejects_empty_ids(async_client):
    resp = await async_client.post(
        "/api/check/start",
        json={"subsystems": ["emr_case首页"], "ids": []},
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# 3) 端到端：start → 协程跑完 → state=done + hits/*.jsonl 有数据
# ---------------------------------------------------------------------------


async def test_check_run_produces_hits_and_terminates(async_client, temp_runs_dir: Path):
    """start 后等待协程跑完（≤30s），state=done，hits 文件存在且至少 1 行"""
    case_ids = _pick_diff_triggering_case_ids(temp_runs_dir, count=3)
    if not case_ids:
        pytest.skip("data/samples/case_header 下无 diff 触发样例")
    payload = {
        "run_id": "r-test-run-001",
        "subsystems": ["emr_case首页"],
        "ids": case_ids,
    }
    resp = await async_client.post("/api/check/start", json=payload)
    assert resp.status_code == 200
    run_id = "r-test-run-001"

    # 等待协程完成（async 客户端能驱动后台任务）
    final_state = await _wait_for_completion(temp_runs_dir, run_id, deadline_s=30.0)
    assert final_state["status"] in ("done", "partial_fail")

    # hits 文件有内容
    hits_dir = temp_runs_dir / run_id / "hits"
    assert hits_dir.exists()
    hits_files = list(hits_dir.glob("*.jsonl"))
    assert hits_files, "未生成任何 hits 文件"
    total_lines = 0
    for hp in hits_files:
        with hp.open("r", encoding="utf-8") as fp:
            total_lines += sum(1 for line in fp if line.strip())
    assert total_lines >= 1, "hits 文件无内容"

    # audit.log 至少 1 行（START_CHECK）
    audit_path = temp_runs_dir / run_id / "audit.log"
    assert audit_path.exists()
    audit_lines = [
        l for l in audit_path.read_text(encoding="utf-8").splitlines() if l.strip()
    ]
    assert len(audit_lines) >= 1
    actions = {json.loads(l)["action"] for l in audit_lines}
    assert "START_CHECK" in actions


# ---------------------------------------------------------------------------
# 4) /api/tickets/confirm + audit.log 行数增长
# ---------------------------------------------------------------------------


async def test_tickets_confirm_creates_ticket_and_audit(
    async_client, temp_runs_dir: Path
):
    """完整链路：start → 跑完 → confirm 工单 → audit.log +1"""
    case_ids = _pick_diff_triggering_case_ids(temp_runs_dir, count=3)
    if not case_ids:
        pytest.skip("data/samples/case_header 下无 diff 触发样例")
    payload = {
        "run_id": "r-test-tickets-001",
        "subsystems": ["emr_case首页"],
        "ids": case_ids,
    }
    resp = await async_client.post("/api/check/start", json=payload)
    assert resp.status_code == 200
    run_id = "r-test-tickets-001"

    # 等待 hits 落盘
    await _wait_for_hits(temp_runs_dir, run_id, deadline_s=30.0)

    # confirm 一条工单
    confirm_body = {
        "run_id": run_id,
        "case_id": case_ids[0],
        "department": "测试科",
        "owner_doctor_id": "D100001",
        "actor": "tester",
    }
    resp = await async_client.post("/api/tickets/confirm", json=confirm_body)
    assert resp.status_code == 200, resp.text
    ticket = resp.json()
    assert ticket["ticket_id"].startswith("T-")
    assert ticket["status"] == "confirmed"
    assert ticket["confirmed_by"] == "tester"
    assert isinstance(ticket["items"], list)

    # 工单文件落盘
    ticket_path = temp_runs_dir / run_id / "tickets" / f"{ticket['ticket_id']}.json"
    assert ticket_path.exists()

    # audit.log 行数 ≥2（START_CHECK + CONFIRM_TICKET）
    audit_lines = [
        l
        for l in (temp_runs_dir / run_id / "audit.log")
        .read_text(encoding="utf-8")
        .splitlines()
        if l.strip()
    ]
    assert len(audit_lines) >= 2
    actions = [json.loads(l)["action"] for l in audit_lines]
    assert "START_CHECK" in actions
    assert "CONFIRM_TICKET" in actions


async def test_tickets_rejects_invalid_transition(
    async_client, temp_runs_dir: Path
):
    """对 confirmed 工单再调 reject → 422（状态机不允许）"""
    case_ids = _pick_diff_triggering_case_ids(temp_runs_dir, count=2)
    if not case_ids:
        pytest.skip("data/samples/case_header 下无 diff 触发样例")
    run_id = "r-test-invalid-001"
    await async_client.post(
        "/api/check/start",
        json={"run_id": run_id, "subsystems": ["emr_case首页"], "ids": case_ids},
    )
    # 等 hits
    await _wait_for_hits(temp_runs_dir, run_id, deadline_s=30.0)

    # 先 confirm
    resp = await async_client.post(
        "/api/tickets/confirm",
        json={"run_id": run_id, "case_id": case_ids[0], "actor": "tester"},
    )
    assert resp.status_code == 200
    ticket_id = resp.json()["ticket_id"]

    # 再 reject → 应当 422
    resp = await async_client.post(
        "/api/tickets/reject",
        json={"run_id": run_id, "ticket_id": ticket_id, "actor": "tester"},
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# 5) /api/tickets/export
# ---------------------------------------------------------------------------


async def test_tickets_export_csv_and_json(async_client, temp_runs_dir: Path):
    """导出 CSV + JSON 双格式"""
    case_ids = _pick_diff_triggering_case_ids(temp_runs_dir, count=2)
    if not case_ids:
        pytest.skip("data/samples/case_header 下无 diff 触发样例")
    run_id = "r-test-export-001"
    await async_client.post(
        "/api/check/start",
        json={"run_id": run_id, "subsystems": ["emr_case首页"], "ids": case_ids},
    )
    await _wait_for_hits(temp_runs_dir, run_id, deadline_s=30.0)

    # confirm 一条
    await async_client.post(
        "/api/tickets/confirm",
        json={"run_id": run_id, "case_id": case_ids[0], "actor": "tester"},
    )

    # export
    resp = await async_client.post(
        "/api/tickets/export",
        json={"run_id": run_id, "format": "all", "out": "tickets_test"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] >= 1
    assert "csv" in body["files"]
    assert "json" in body["files"]
    # CSV 含 UTF-8 BOM
    csv_path = Path(body["files"]["csv"])
    assert csv_path.exists()
    raw = csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")


# ---------------------------------------------------------------------------
# 6) /api/hits/{run_id}
# ---------------------------------------------------------------------------


async def test_hits_list_returns_summary(async_client, temp_runs_dir: Path):
    case_ids = _pick_diff_triggering_case_ids(temp_runs_dir, count=2)
    if not case_ids:
        pytest.skip("data/samples/case_header 下无 diff 触发样例")
    run_id = "r-test-hits-001"
    await async_client.post(
        "/api/check/start",
        json={"run_id": run_id, "subsystems": ["emr_case首页"], "ids": case_ids},
    )
    await _wait_for_hits(temp_runs_dir, run_id, deadline_s=30.0)

    resp = await async_client.get(f"/api/hits/{run_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == run_id
    assert body["total"] >= 1
    assert len(body["subsystems"]) >= 1
    sub = body["subsystems"][0]
    assert sub["subsystem"] == "emr_case首页"
    assert sub["hits"] >= 1

    # 拉 subsystem 明细
    resp = await async_client.get(f"/api/hits/{run_id}/emr_case首页")
    assert resp.status_code == 200
    detail = resp.json()
    assert detail["returned"] >= 1
    assert detail["hits"][0]["case_id"] == case_ids[0]


async def test_hits_returns_empty_for_missing_run(async_client):
    resp = await async_client.get("/api/hits/r-does-not-exist")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 0
    assert body["subsystems"] == []


# ---------------------------------------------------------------------------
# 7) audit.log 行数（≥4：START_CHECK + CONFIRM_TICKET + EXPORT_TICKET + 额外 START_CHECK）
# ---------------------------------------------------------------------------


async def test_audit_log_full_pipeline(async_client, temp_runs_dir: Path):
    """完整链路：start + 2 confirms + export → audit.log 行数 ≥4 + 各动作齐"""
    case_ids = _pick_diff_triggering_case_ids(temp_runs_dir, count=2)
    if not case_ids:
        pytest.skip("data/samples/case_header 下无 diff 触发样例")
    run_id = "r-test-audit-001"
    await async_client.post(
        "/api/check/start",
        json={"run_id": run_id, "subsystems": ["emr_case首页"], "ids": case_ids},
    )
    await _wait_for_hits(temp_runs_dir, run_id, deadline_s=30.0)

    # confirm 2 条工单 + export = 4 行审计
    await async_client.post(
        "/api/tickets/confirm",
        json={"run_id": run_id, "case_id": case_ids[0], "actor": "tester"},
    )
    if len(case_ids) >= 2:
        await async_client.post(
            "/api/tickets/confirm",
            json={"run_id": run_id, "case_id": case_ids[1], "actor": "tester2"},
        )
    await async_client.post(
        "/api/tickets/export",
        json={"run_id": run_id, "format": "all", "out": "tickets_audit"},
    )

    audit_path = temp_runs_dir / run_id / "audit.log"
    assert audit_path.exists()
    audit_lines = [
        l for l in audit_path.read_text(encoding="utf-8").splitlines() if l.strip()
    ]
    assert len(audit_lines) >= 4, f"audit.log 仅 {len(audit_lines)} 行"
    actions = [json.loads(l)["action"] for l in audit_lines]
    assert "START_CHECK" in actions
    assert actions.count("CONFIRM_TICKET") >= 2
    assert "EXPORT_TICKET" in actions
