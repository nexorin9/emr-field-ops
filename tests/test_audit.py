"""tests.test_audit — AuditLogger + append_audit 单元测试（T13）

覆盖（按 task.json §13 步骤 2）：
  - append_audit 5 条 → audit.log 行数 = 5
  - payload_hash 校验（sha256 前缀 + 64 hex）
  - 并发写无丢失（多线程 append 100 条 → 行数 = 100）
  - actor / action / ts 字段完整 + ts 是 ISO 8601
  - AuditLogger 类 API（append / count_lines / read_lines）
  - create_audit_logger 工厂方法
  - ticket_id 可选
  - payload 为 None 时不写 payload 字段
  - actor 空字符串抛 TypeError
  - AuditAction 枚举值完整（含 T13 新增的 9 项）
  - 字段口径与 spec §2 / §4 closure_dimensions「安全审计」一致
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import pytest

from emr_field_ops.audit import (
    AuditAction,
    AuditLogger,
    append_audit,
    count_audit_lines,
    create_audit_logger,
    read_audit_lines,
)


# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def runs_dir(tmp_path: Path) -> Path:
    """临时 RUNS_DIR（每次测试独立）"""
    runs = tmp_path / "runs"
    runs.mkdir()
    return runs


# ISO 8601 UTC（含 +00:00 后缀或 Z 后缀）
_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(\+00:00|Z)$"
)


def _is_iso8601(ts: str) -> bool:
    """校验 ts 是否形如 2026-08-27T10:32:11+00:00"""
    if not _ISO_RE.match(ts):
        return False
    # datetime 能解析（容忍 +00:00 / Z）
    try:
        datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _expected_hash(payload) -> str:
    """手工计算期望 sha256（与 _hash_payload 同口径）"""
    if payload is None:
        raw = ""
    else:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 1. append_audit 5 条 → 行数 = 5
# ---------------------------------------------------------------------------


class TestAppendFiveRecords:
    def test_append_audit_writes_five_lines(self, runs_dir: Path):
        run_id = "r-2026-08-27-001"
        for i in range(5):
            append_audit(
                runs_dir=runs_dir,
                run_id=run_id,
                action=AuditAction.START_CHECK,
                actor="api",
                payload={"iteration": i, "case_id": f"DA{i:010d}"},
            )
        assert count_audit_lines(runs_dir, run_id) == 5

    def test_append_audit_writes_jsonl_lines(self, runs_dir: Path):
        run_id = "r-2026-08-27-002"
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.CONFIRM_TICKET,
            actor="director-D100245",
            payload={"ticket_id": "T-r-001-007"},
            ticket_id="T-r-001-007",
        )
        path = runs_dir / run_id / "audit.log"
        raw_lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(raw_lines) == 1
        # 每行是合法 JSON
        rec = json.loads(raw_lines[0])
        assert rec["actor"] == "director-D100245"
        assert rec["action"] == "CONFIRM_TICKET"
        assert rec["run_id"] == run_id

    def test_empty_run_returns_zero_lines(self, runs_dir: Path):
        assert count_audit_lines(runs_dir, "r-nonexistent") == 0
        assert read_audit_lines(runs_dir, "r-nonexistent") == []


# ---------------------------------------------------------------------------
# 2. payload_hash 校验
# ---------------------------------------------------------------------------


class TestPayloadHash:
    def test_payload_hash_sha256_prefix_and_64hex(self, runs_dir: Path):
        run_id = "r-2026-08-27-003"
        payload = {"ticket_id": "T-1", "department": "呼吸内科"}
        record = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.CONFIRM_TICKET,
            actor="director-D100245",
            payload=payload,
        )
        h = record["payload_hash"]
        assert h.startswith("sha256:")
        assert len(h) == len("sha256:") + 64  # 64 hex chars
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", h)

    def test_payload_hash_matches_expected(self, runs_dir: Path):
        run_id = "r-2026-08-27-004"
        payload = {"k": "v", "n": 1, "items": [1, 2, 3]}
        record = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.EXPORT_TICKET,
            actor="cli",
            payload=payload,
        )
        assert record["payload_hash"] == _expected_hash(payload)

    def test_payload_hash_differs_for_different_payloads(self, runs_dir: Path):
        run_id = "r-2026-08-27-005"
        r1 = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.START_CHECK,
            actor="api",
            payload={"a": 1},
        )
        r2 = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.START_CHECK,
            actor="api",
            payload={"a": 2},
        )
        assert r1["payload_hash"] != r2["payload_hash"]

    def test_payload_hash_for_none_payload(self, runs_dir: Path):
        run_id = "r-2026-08-27-006"
        r = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.STOP_CHECK,
            actor="api",
        )
        # None payload → sha256("")
        assert r["payload_hash"] == _expected_hash(None)
        assert r["payload_hash"] == "sha256:" + hashlib.sha256(b"").hexdigest()
        # None 时不写 payload 字段
        assert "payload" not in r


# ---------------------------------------------------------------------------
# 3. actor / action / ts 字段完整
# ---------------------------------------------------------------------------


class TestRequiredFields:
    def test_actor_action_run_id_present(self, runs_dir: Path):
        run_id = "r-2026-08-27-007"
        r = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.FETCH_CASE,
            actor="checker-emr_case首页",
            payload={"case_id": "DA20260800123"},
        )
        assert r["actor"] == "checker-emr_case首页"
        assert r["action"] == "FETCH_CASE"
        assert r["run_id"] == run_id
        assert "ts" in r
        assert "payload_hash" in r

    def test_ts_is_iso8601(self, runs_dir: Path):
        run_id = "r-2026-08-27-008"
        r = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.START_CHECK,
            actor="api",
            payload={},
        )
        assert _is_iso8601(r["ts"]), f"ts 不是合法 ISO 8601: {r['ts']}"

    def test_ticket_id_optional(self, runs_dir: Path):
        run_id = "r-2026-08-27-009"
        # 不传 ticket_id
        r1 = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.START_CHECK,
            actor="api",
            payload={},
        )
        assert "ticket_id" not in r1
        # 传 ticket_id
        r2 = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.CONFIRM_TICKET,
            actor="director-D100245",
            payload={},
            ticket_id="T-r-001-001",
        )
        assert r2["ticket_id"] == "T-r-001-001"

    def test_action_accepts_string_value(self, runs_dir: Path):
        """AuditAction 枚举之外的字符串也能传入（向前兼容）"""
        run_id = "r-2026-08-27-010"
        r = append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action="CUSTOM_ACTION",
            actor="api",
            payload={},
        )
        assert r["action"] == "CUSTOM_ACTION"

    def test_actor_empty_string_raises(self, runs_dir: Path):
        run_id = "r-2026-08-27-011"
        with pytest.raises(TypeError, match="actor must be a non-empty string"):
            append_audit(
                runs_dir=runs_dir,
                run_id=run_id,
                action=AuditAction.START_CHECK,
                actor="",
            )

    def test_actor_non_string_raises(self, runs_dir: Path):
        run_id = "r-2026-08-27-012"
        with pytest.raises(TypeError, match="actor must be a non-empty string"):
            append_audit(
                runs_dir=runs_dir,
                run_id=run_id,
                action=AuditAction.START_CHECK,
                actor=123,  # type: ignore[arg-type]
            )


# ---------------------------------------------------------------------------
# 4. 并发写无丢失
# ---------------------------------------------------------------------------


class TestConcurrency:
    def test_concurrent_append_no_loss_50_threads(self, runs_dir: Path):
        """50 个线程并发 append 各 2 条 → 100 行不丢不交错"""
        run_id = "r-2026-08-27-concurrent"

        def worker(thread_id: int):
            for i in range(2):
                append_audit(
                    runs_dir=runs_dir,
                    run_id=run_id,
                    action=AuditAction.FETCH_CASE,
                    actor=f"worker-{thread_id}",
                    payload={"thread": thread_id, "iteration": i},
                )

        with ThreadPoolExecutor(max_workers=50) as pool:
            futures = [pool.submit(worker, tid) for tid in range(50)]
            for f in as_completed(futures):
                # 任何一个抛错就失败（不会发生，但显式处理）
                f.result()

        assert count_audit_lines(runs_dir, run_id) == 100

    def test_concurrent_append_each_line_is_valid_json(self, runs_dir: Path):
        """并发 append 后每行均能 JSON 解析（行不交错 → 完整 JSON）"""
        run_id = "r-2026-08-27-concurrent2"

        def worker(thread_id: int):
            append_audit(
                runs_dir=runs_dir,
                run_id=run_id,
                action=AuditAction.START_CHECK,
                actor=f"t-{thread_id}",
                payload={"x": thread_id * 1000},
            )

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        lines = read_audit_lines(runs_dir, run_id)
        assert len(lines) == 20
        # 每行 ts / actor / payload_hash 必含
        for rec in lines:
            assert "ts" in rec
            assert "actor" in rec
            assert rec["actor"].startswith("t-")
            assert "payload_hash" in rec
            assert rec["payload_hash"].startswith("sha256:")


# ---------------------------------------------------------------------------
# 5. AuditLogger 类 API
# ---------------------------------------------------------------------------


class TestAuditLoggerClass:
    def test_audit_logger_init_and_path(self, runs_dir: Path):
        run_id = "r-2026-08-27-013"
        logger = AuditLogger(runs_dir=runs_dir, run_id=run_id)
        assert logger.runs_dir == runs_dir
        assert logger.run_id == run_id
        assert logger.log_path == runs_dir / run_id / "audit.log"

    def test_audit_logger_append_returns_record(self, runs_dir: Path):
        run_id = "r-2026-08-27-014"
        logger = AuditLogger(runs_dir=runs_dir, run_id=run_id)
        rec = logger.append(
            action=AuditAction.CONFIRM_TICKET,
            actor="director-D100245",
            payload={"ticket_id": "T-1"},
            ticket_id="T-1",
        )
        assert rec["action"] == "CONFIRM_TICKET"
        assert rec["actor"] == "director-D100245"
        assert rec["ticket_id"] == "T-1"
        assert rec["payload_hash"].startswith("sha256:")

    def test_audit_logger_count_lines(self, runs_dir: Path):
        run_id = "r-2026-08-27-015"
        logger = AuditLogger(runs_dir=runs_dir, run_id=run_id)
        assert logger.count_lines() == 0
        logger.append(action=AuditAction.START_CHECK, actor="api", payload={"a": 1})
        logger.append(action=AuditAction.STOP_CHECK, actor="api", payload={"a": 2})
        assert logger.count_lines() == 2

    def test_audit_logger_read_lines(self, runs_dir: Path):
        run_id = "r-2026-08-27-016"
        logger = AuditLogger(runs_dir=runs_dir, run_id=run_id)
        logger.append(action=AuditAction.START_CHECK, actor="api", payload={"step": 1})
        logger.append(action=AuditAction.STOP_CHECK, actor="api", payload={"step": 2})
        lines = logger.read_lines()
        assert len(lines) == 2
        assert lines[0]["action"] == "START_CHECK"
        assert lines[1]["action"] == "STOP_CHECK"


# ---------------------------------------------------------------------------
# 6. create_audit_logger 工厂方法
# ---------------------------------------------------------------------------


class TestCreateAuditLogger:
    def test_factory_returns_audit_logger_instance(self, runs_dir: Path):
        run_id = "r-2026-08-27-017"
        logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
        assert isinstance(logger, AuditLogger)
        assert logger.run_id == run_id
        assert logger.runs_dir == runs_dir

    def test_factory_two_calls_distinct_instances(self, runs_dir: Path):
        l1 = create_audit_logger(runs_dir=runs_dir, run_id="r-1")
        l2 = create_audit_logger(runs_dir=runs_dir, run_id="r-2")
        assert l1 is not l2
        assert l1.run_id != l2.run_id


# ---------------------------------------------------------------------------
# 7. AuditAction 枚举值完整
# ---------------------------------------------------------------------------


class TestAuditActionEnum:
    def test_required_action_values_present(self):
        # spec §4 + T13 任务定义
        required = {
            "START_CHECK",
            "STOP_CHECK",
            "CONFIRM_TICKET",
            "REJECT_TICKET",
            "EXPORT_TICKET",
            "FETCH_CASE",
            "COMPARE_BASELINE",
            "RUN_SUMMARY",
            "ALIAS_TABLE_VALIDATE",
        }
        actual = {a.value for a in AuditAction}
        assert required <= actual

    def test_action_is_str_enum(self):
        # str 继承 → 与 Pydantic v2 / JSON 序列化兼容
        assert AuditAction.START_CHECK == "START_CHECK"
        assert isinstance(AuditAction.START_CHECK, str)

    def test_all_actions_have_string_values(self):
        for a in AuditAction:
            assert isinstance(a.value, str)
            assert a.value  # 非空


# ---------------------------------------------------------------------------
# 8. 字段口径与 spec §2 / §4 一致（端到端回归）
# ---------------------------------------------------------------------------


class TestSpecAlignment:
    def test_full_pipeline_records_field_coverage(self, runs_dir: Path):
        """模拟 1 个完整 run（start → 2 个 fetch → stop）→ 5 行覆盖核心字段"""
        run_id = "r-2026-08-27-full"
        # 启动
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.START_CHECK,
            actor="api",
            payload={
                "subsystems": ["emr_case首页", "emr_consent"],
                "ids": ["DA20260800123", "DA20260800456"],
                "time_window": {"from": "2026-08-01", "to": "2026-08-27"},
            },
        )
        # 2 个 fetch
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.FETCH_CASE,
            actor="checker-emr_case首页",
            payload={"subsystem": "emr_case首页", "case_id": "DA20260800123"},
        )
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.FETCH_CASE,
            actor="checker-emr_consent",
            payload={"subsystem": "emr_consent", "case_id": "DA20260800456"},
        )
        # 1 个 confirm
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.CONFIRM_TICKET,
            actor="director-D100245",
            payload={"ticket_id": "T-r-001-001", "items_count": 3},
            ticket_id="T-r-001-001",
        )
        # 1 个 export
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.EXPORT_TICKET,
            actor="cli",
            payload={"format": "csv", "rows": 5, "out": "tickets.csv"},
        )

        lines = read_audit_lines(runs_dir, run_id)
        assert len(lines) == 5
        # 每行字段口径与 spec §2 / §4 一致
        for rec in lines:
            assert set(rec.keys()) >= {"ts", "actor", "action", "run_id", "payload_hash"}
        # 第一行是 START_CHECK
        assert lines[0]["action"] == "START_CHECK"
        # confirm 行带 ticket_id
        confirm = next(r for r in lines if r["action"] == "CONFIRM_TICKET")
        assert confirm["ticket_id"] == "T-r-001-001"


# ---------------------------------------------------------------------------
# 9. JSONL 行格式（compact separators + UTF-8 + 末行 newline）
# ---------------------------------------------------------------------------


class TestJsonlFormat:
    def test_each_line_ends_with_newline(self, runs_dir: Path):
        run_id = "r-2026-08-27-format"
        for i in range(3):
            append_audit(
                runs_dir=runs_dir,
                run_id=run_id,
                action=AuditAction.START_CHECK,
                actor="api",
                payload={"i": i},
            )
        raw = (runs_dir / run_id / "audit.log").read_text(encoding="utf-8")
        assert raw.endswith("\n")
        # 行数（含尾换行）= 3 行 → splitlines 后 3 元素
        assert len([ln for ln in raw.splitlines() if ln.strip()]) == 3

    def test_no_indent_compact_separators(self, runs_dir: Path):
        run_id = "r-2026-08-27-format2"
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.START_CHECK,
            actor="api",
            payload={"a": 1, "b": 2},
        )
        raw = (runs_dir / run_id / "audit.log").read_text(encoding="utf-8").strip()
        # compact separators → 无缩进、无换行（除末尾 \n）
        assert "\n" not in raw
        # 不含 prettify 风格的 ": " （带空格的 key/value 分隔符）
        # compact 用 ":" 无空格；如果有 prettify 风格会有 ": "
        assert ": " not in raw
        # 验证 JSON 能解析回来
        rec = json.loads(raw)
        assert rec["payload"] == {"a": 1, "b": 2}


# ---------------------------------------------------------------------------
# 10. 后续调用点预留（T20/T21/T26/T31/T32 用 AuditLogger）
# ---------------------------------------------------------------------------


class TestFutureCallPoints:
    def test_cli_export_tickets_can_use_audit_logger(self, runs_dir: Path):
        """模拟 T20 export_tickets CLI 调 AuditLogger"""
        run_id = "r-2026-08-27-export"
        logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
        logger.append(
            action=AuditAction.EXPORT_TICKET,
            actor="cli",
            payload={"format": "csv", "rows": 12, "out": "tickets.csv"},
        )
        assert logger.count_lines() == 1

    def test_cli_compare_baseline_can_use_audit_logger(self, runs_dir: Path):
        """模拟 T21 compare_baseline CLI 调 AuditLogger"""
        run_id = "r-2026-08-27-compare"
        logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
        logger.append(
            action=AuditAction.COMPARE_BASELINE,
            actor="cli",
            payload={"diff_both": 5, "diff_crawler_only": 2, "diff_baseline_only": 1},
        )
        assert logger.count_lines() == 1

    def test_cli_alias_table_validate_can_use_audit_logger(self, runs_dir: Path):
        """模拟 T32 alias_table_validate CLI 调 AuditLogger"""
        run_id = "r-2026-08-27-validate"
        logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
        logger.append(
            action=AuditAction.ALIAS_TABLE_VALIDATE,
            actor="cli",
            payload={"warn": 2, "error": 0, "fields_covered": 21},
        )
        assert logger.count_lines() == 1

    def test_state_machine_transition_can_use_audit_logger(self, runs_dir: Path):
        """模拟 state.py 状态机推进时写审计（人工审核显式记录 actor）"""
        run_id = "r-2026-08-27-state"
        logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
        logger.append(
            action=AuditAction.CONFIRM_TICKET,
            actor="director-D100245",
            payload={"frm": "pending", "to": "confirmed"},
            ticket_id="T-r-001-007",
        )
        lines = logger.read_lines()
        assert lines[0]["payload"]["frm"] == "pending"
        assert lines[0]["payload"]["to"] == "confirmed"
        assert lines[0]["actor"] == "director-D100245"