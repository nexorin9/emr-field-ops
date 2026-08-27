"""tests.test_export_tickets — 整改工单导出 CLI 单元测试（T20）

覆盖（task.json §20 步骤 2）：
  - 建 3 个工单 → 跑 export → 校验 CSV 行数 + JSON 字段完整性 + UTF-8 BOM +
    audit.log 行数 +1
  - format=csv / json / all / 默认 4 种分支
  - 空 run / run 不存在 / 非法 format 报错
  - CSV 字段顺序与 spec §2.3 + T8 端点输出口径一致
  - 写入 JSON 含完整 items[]（不被 CSV 列截断）
  - 排序按 ticket_id 升序（与 T8 端点行为一致）
  - 损坏 JSON 工单跳过，不影响其它工单导出
  - argparse CLI 端点（main）端到端：stdout 输出 + 退出码 0
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from emr_field_ops.audit import AuditAction, count_audit_lines, read_audit_lines
from emr_field_ops.export_tickets import (
    CSV_FIELDS,
    DEFAULT_OUT_BASENAME,
    ExportTicketsError,
    _read_tickets,
    _write_tickets_csv,
    _write_tickets_json,
    export_tickets,
    main,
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


@pytest.fixture()
def run_id() -> str:
    """固定 run_id（便于断言文件名）"""
    return "r-2026-08-27-test"


def _make_ticket(
    ticket_id: str,
    case_id: str,
    *,
    department: str = "呼吸内科",
    owner_doctor_id: str = "D100245",
    status: str = "confirmed",
    confirmed_by: str = "director-D100245",
    items: List[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    """构造测试用 ticket dict（与 T8 routers/tickets.py 字段一致）"""
    return {
        "ticket_id": ticket_id,
        "run_id": "r-2026-08-27-test",
        "case_id": case_id,
        "department": department,
        "owner_doctor_id": owner_doctor_id,
        "items": items
        or [
            {
                "subsystem": "emr_case首页",
                "field": "discharge_diagnosis_icd10",
                "actual": "Z0000",
                "expected": "Z00.00",
                "diff_type": "口径差",
                "rule_id": "首页-口径差-出院主诊断ICD10",
                "severity": "high",
            },
        ],
        "status": status,
        "created_at": "2026-08-27T10:32:11+00:00",
        "confirmed_by": confirmed_by,
        "confirmed_at": "2026-08-27T10:33:00+00:00",
    }


def _write_three_tickets(runs_dir: Path, run_id: str) -> List[str]:
    """建 3 个工单（按 ticket_id 非升序写入，验证排序正确性）"""
    ticket_ids = ["T-r-test-002", "T-r-test-001", "T-r-test-003"]
    tickets_dir = runs_dir / run_id / "tickets"
    tickets_dir.mkdir(parents=True, exist_ok=True)
    for tid in ticket_ids:
        ticket = _make_ticket(tid, f"DA{abs(hash(tid)) % 10**10:010d}")
        (tickets_dir / f"{tid}.json").write_text(
            json.dumps(ticket, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return sorted(ticket_ids)


# ---------------------------------------------------------------------------
# 单元测试：_read_tickets
# ---------------------------------------------------------------------------


class TestReadTickets:
    def test_read_tickets_sorts_by_ticket_id(self, runs_dir: Path, run_id: str) -> None:
        ids = _write_three_tickets(runs_dir, run_id)
        tickets = _read_tickets(runs_dir, run_id)
        assert [t["ticket_id"] for t in tickets] == ids

    def test_read_tickets_returns_empty_when_no_tickets_dir(
        self, runs_dir: Path, run_id: str
    ) -> None:
        # tickets 目录不存在 → 空列表（上层 export_tickets 抛 ExportTicketsError）
        assert _read_tickets(runs_dir, run_id) == []

    def test_read_tickets_skips_corrupted_json(
        self, runs_dir: Path, run_id: str
    ) -> None:
        tickets_dir = runs_dir / run_id / "tickets"
        tickets_dir.mkdir(parents=True, exist_ok=True)
        # 损坏 JSON
        (tickets_dir / "T-r-test-bad.json").write_text("{not-json", encoding="utf-8")
        # 正常工单
        good = _make_ticket("T-r-test-good", "DA0000000001")
        (tickets_dir / "T-r-test-good.json").write_text(
            json.dumps(good, ensure_ascii=False), encoding="utf-8"
        )
        tickets = _read_tickets(runs_dir, run_id)
        assert len(tickets) == 1
        assert tickets[0]["ticket_id"] == "T-r-test-good"

    def test_read_tickets_skips_non_dict_payload(
        self, runs_dir: Path, run_id: str
    ) -> None:
        tickets_dir = runs_dir / run_id / "tickets"
        tickets_dir.mkdir(parents=True, exist_ok=True)
        # 非 dict（如 list）应跳过
        (tickets_dir / "T-r-test-list.json").write_text("[1,2,3]", encoding="utf-8")
        good = _make_ticket("T-r-test-good", "DA0000000001")
        (tickets_dir / "T-r-test-good.json").write_text(
            json.dumps(good, ensure_ascii=False), encoding="utf-8"
        )
        tickets = _read_tickets(runs_dir, run_id)
        assert len(tickets) == 1


# ---------------------------------------------------------------------------
# 单元测试：_write_tickets_csv
# ---------------------------------------------------------------------------


class TestWriteTicketsCsv:
    def test_csv_writes_header_and_rows(
        self, runs_dir: Path, run_id: str
    ) -> None:
        tickets = [
            _make_ticket("T-a", "DA0000000001"),
            _make_ticket("T-b", "DA0000000002"),
        ]
        path = runs_dir / run_id / "out.csv"
        rows_written = _write_tickets_csv(path, tickets)
        assert rows_written == 1 + len(tickets)  # header + N 行
        # 用 utf-8-sig 解码 → BOM 自动剥离
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            reader = csv.DictReader(fp)
            rows = list(reader)
        assert rows[0]["ticket_id"] == "T-a"
        assert rows[1]["ticket_id"] == "T-b"

    def test_csv_uses_utf8_bom(self, runs_dir: Path, run_id: str) -> None:
        tickets = [_make_ticket("T-a", "DA0000000001")]
        path = runs_dir / run_id / "out.csv"
        _write_tickets_csv(path, tickets)
        raw = path.read_bytes()
        # UTF-8 BOM = EF BB BF
        assert raw[:3] == b"\xef\xbb\xbf"

    def test_csv_field_order_matches_spec(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """CSV 列序必须与 spec §2.3 + T8 端点输出口径一致"""
        tickets = [_make_ticket("T-a", "DA0000000001")]
        path = runs_dir / run_id / "out.csv"
        _write_tickets_csv(path, tickets)
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            reader = csv.reader(fp)
            header = next(reader)
        assert header == CSV_FIELDS

    def test_csv_serializes_items_as_json(
        self, runs_dir: Path, run_id: str
    ) -> None:
        tickets = [
            _make_ticket(
                "T-a",
                "DA0000000001",
                items=[
                    {"subsystem": "emr_order", "field": "order_time", "diff_type": "时间序冲突"},
                    {"subsystem": "emr_consent", "field": "signature_status", "diff_type": "签字缺失"},
                ],
            ),
        ]
        path = runs_dir / run_id / "out.csv"
        _write_tickets_csv(path, tickets)
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            reader = csv.DictReader(fp)
            row = next(reader)
        assert row["items_count"] == "2"
        # items_json 是合法 JSON
        items = json.loads(row["items_json"])
        assert len(items) == 2
        assert items[0]["subsystem"] == "emr_order"

    def test_csv_handles_missing_items_field(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """无 items 字段（损坏工单）→ items_count=0 + items_json=[]"""
        ticket = _make_ticket("T-a", "DA0000000001")
        del ticket["items"]
        path = runs_dir / run_id / "out.csv"
        _write_tickets_csv(path, [ticket])
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            reader = csv.DictReader(fp)
            row = next(reader)
        assert row["items_count"] == "0"
        assert row["items_json"] == "[]"

    def test_csv_handles_non_list_items(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """items 不是 list（如 str 损坏数据）→ items_count=0 + items_json=[]（容错）"""
        ticket = _make_ticket("T-a", "DA0000000001")
        ticket["items"] = "corrupted-string-not-a-list"  # 显式构造非法 items
        path = runs_dir / run_id / "out.csv"
        _write_tickets_csv(path, [ticket])
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            reader = csv.DictReader(fp)
            row = next(reader)
        assert row["items_count"] == "0"
        assert row["items_json"] == "[]"


# ---------------------------------------------------------------------------
# 单元测试：_write_tickets_json
# ---------------------------------------------------------------------------


class TestWriteTicketsJson:
    def test_json_contains_run_id_and_tickets(
        self, runs_dir: Path, run_id: str
    ) -> None:
        tickets = [
            _make_ticket("T-a", "DA0000000001"),
            _make_ticket("T-b", "DA0000000002"),
        ]
        path = runs_dir / run_id / "out.json"
        _write_tickets_json(path, run_id, tickets)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["run_id"] == run_id
        assert data["count"] == 2
        assert len(data["tickets"]) == 2
        assert data["tickets"][0]["ticket_id"] == "T-a"

    def test_json_preserves_full_items(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """JSON 完整保留 items[]（不被 CSV 列截断）"""
        items = [
            {"subsystem": "emr_nursing", "field": "temperature_value", "diff_type": "缺项"},
        ]
        ticket = _make_ticket("T-a", "DA0000000001", items=items)
        path = runs_dir / run_id / "out.json"
        _write_tickets_json(path, run_id, [ticket])
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["tickets"][0]["items"] == items

    def test_json_has_exported_at_timestamp(
        self, runs_dir: Path, run_id: str
    ) -> None:
        tickets = [_make_ticket("T-a", "DA0000000001")]
        path = runs_dir / run_id / "out.json"
        _write_tickets_json(path, run_id, tickets)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert "exported_at" in data
        # ISO 8601 包含日期部分
        assert data["exported_at"][:10].count("-") == 2


# ---------------------------------------------------------------------------
# 集成测试：export_tickets 主流程
# ---------------------------------------------------------------------------


class TestExportTicketsMain:
    def test_export_all_writes_csv_and_json(
        self, runs_dir: Path, run_id: str
    ) -> None:
        ids = _write_three_tickets(runs_dir, run_id)
        result = export_tickets(
            runs_dir=runs_dir, run_id=run_id, out_basename="tickets", fmt="all"
        )
        assert result["run_id"] == run_id
        assert result["count"] == 3
        assert "csv" in result["files"]
        assert "json" in result["files"]
        # 文件实际生成
        assert Path(result["files"]["csv"]).exists()
        assert Path(result["files"]["json"]).exists()
        # audit 写入
        assert "audit_record" in result
        assert result["audit_record"]["action"] == "EXPORT_TICKET"

    def test_export_writes_audit_with_one_line(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """跑 export → audit.log 行数 +1"""
        _write_three_tickets(runs_dir, run_id)
        before = count_audit_lines(runs_dir, run_id)
        export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="all", actor="cli-test")
        after = count_audit_lines(runs_dir, run_id)
        assert after == before + 1

    def test_export_audit_payload_includes_format_and_count(
        self, runs_dir: Path, run_id: str
    ) -> None:
        _write_three_tickets(runs_dir, run_id)
        export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="csv", actor="cli-test")
        lines = read_audit_lines(runs_dir, run_id)
        assert len(lines) == 1
        rec = lines[0]
        assert rec["actor"] == "cli-test"
        assert rec["action"] == AuditAction.EXPORT_TICKET.value
        assert rec["run_id"] == run_id
        # payload 含 format / count / out_basename / files
        assert rec["payload"]["format"] == "csv"
        assert rec["payload"]["count"] == 3
        assert rec["payload"]["out_basename"] == "tickets"
        assert "csv" in rec["payload"]["files"]
        # payload_hash 防篡改
        assert rec["payload_hash"].startswith("sha256:")
        assert len(rec["payload_hash"]) == len("sha256:") + 64

    def test_export_csv_only(self, runs_dir: Path, run_id: str) -> None:
        _write_three_tickets(runs_dir, run_id)
        result = export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="csv")
        assert "csv" in result["files"]
        assert "json" not in result["files"]
        assert Path(result["files"]["csv"]).exists()

    def test_export_json_only(self, runs_dir: Path, run_id: str) -> None:
        _write_three_tickets(runs_dir, run_id)
        result = export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="json")
        assert "json" in result["files"]
        assert "csv" not in result["files"]
        assert Path(result["files"]["json"]).exists()

    def test_export_with_custom_out_basename(
        self, runs_dir: Path, run_id: str
    ) -> None:
        _write_three_tickets(runs_dir, run_id)
        result = export_tickets(
            runs_dir=runs_dir, run_id=run_id, fmt="all", out_basename="my_export"
        )
        assert result["files"]["csv"].endswith("my_export.csv")
        assert result["files"]["json"].endswith("my_export.json")

    def test_export_default_format_is_all(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """不传 fmt → 默认 all（CSV + JSON 双格式）"""
        _write_three_tickets(runs_dir, run_id)
        result = export_tickets(runs_dir=runs_dir, run_id=run_id)
        assert "csv" in result["files"]
        assert "json" in result["files"]

    def test_export_default_out_basename(self, runs_dir: Path, run_id: str) -> None:
        """不传 out_basename → 默认 tickets"""
        _write_three_tickets(runs_dir, run_id)
        result = export_tickets(runs_dir=runs_dir, run_id=run_id)
        assert result["files"]["csv"].endswith(f"{DEFAULT_OUT_BASENAME}.csv")
        assert result["files"]["json"].endswith(f"{DEFAULT_OUT_BASENAME}.json")

    def test_export_sorts_tickets_by_ticket_id(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """CSV 行序与 ticket_id 升序一致"""
        _write_three_tickets(runs_dir, run_id)
        result = export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="csv")
        with Path(result["files"]["csv"]).open("r", encoding="utf-8-sig", newline="") as fp:
            reader = csv.DictReader(fp)
            rows = list(reader)
        ticket_ids = [r["ticket_id"] for r in rows]
        assert ticket_ids == sorted(ticket_ids)
        assert ticket_ids == ["T-r-test-001", "T-r-test-002", "T-r-test-003"]

    def test_export_raises_when_no_tickets(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """run 目录不存在 → ExportTicketsError"""
        with pytest.raises(ExportTicketsError, match="run 暂无工单"):
            export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="all")

    def test_export_raises_when_empty_tickets_dir(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """tickets 目录存在但无 JSON 工单 → ExportTicketsError"""
        (runs_dir / run_id / "tickets").mkdir(parents=True)
        with pytest.raises(ExportTicketsError, match="run 暂无工单"):
            export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="all")

    def test_export_raises_on_invalid_format(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """非法 fmt → ExportTicketsError"""
        _write_three_tickets(runs_dir, run_id)
        with pytest.raises(ExportTicketsError, match="非法 format"):
            export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="xml")

    def test_export_runs_to_cuttoff_no_corrupted(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """损坏 JSON 工单跳过，正常工单仍可导出"""
        tickets_dir = runs_dir / run_id / "tickets"
        tickets_dir.mkdir(parents=True, exist_ok=True)
        # 损坏
        (tickets_dir / "T-r-test-bad.json").write_text("{garbage", encoding="utf-8")
        # 2 个正常
        for tid in ("T-r-test-001", "T-r-test-002"):
            t = _make_ticket(tid, "DA0000000001")
            (tickets_dir / f"{tid}.json").write_text(
                json.dumps(t, ensure_ascii=False), encoding="utf-8"
            )
        result = export_tickets(runs_dir=runs_dir, run_id=run_id, fmt="all")
        assert result["count"] == 2  # 损坏被跳过


# ---------------------------------------------------------------------------
# 集成测试：argparse CLI 端点（main）
# ---------------------------------------------------------------------------


class TestMainCli:
    def test_main_returns_0_on_success(
        self, runs_dir: Path, run_id: str, capsys
    ) -> None:
        _write_three_tickets(runs_dir, run_id)
        rc = main(["--runs-dir", str(runs_dir), run_id, "--format", "csv"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "OK" in out
        assert run_id in out

    def test_main_returns_1_on_no_tickets(
        self, runs_dir: Path, run_id: str, capsys
    ) -> None:
        rc = main(["--runs-dir", str(runs_dir), run_id, "--format", "all"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "失败" in err or "暂无工单" in err

    def test_main_supports_out_flag(
        self, runs_dir: Path, run_id: str, capsys
    ) -> None:
        _write_three_tickets(runs_dir, run_id)
        rc = main(
            [
                "--runs-dir",
                str(runs_dir),
                run_id,
                "--out",
                "custom_export",
                "--format",
                "csv",
            ]
        )
        assert rc == 0
        csv_path = runs_dir / run_id / "custom_export.csv"
        assert csv_path.exists()

    def test_main_supports_actor_flag(
        self, runs_dir: Path, run_id: str
    ) -> None:
        _write_three_tickets(runs_dir, run_id)
        rc = main(
            [
                "--runs-dir",
                str(runs_dir),
                run_id,
                "--format",
                "csv",
                "--actor",
                "director-D999999",
            ]
        )
        assert rc == 0
        lines = read_audit_lines(runs_dir, run_id)
        assert lines[0]["actor"] == "director-D999999"


# ---------------------------------------------------------------------------
# 端到端 subprocess 测试：python -m emr_field_ops.export_tickets
# ---------------------------------------------------------------------------


# emr-field-ops 项目根（cwd = 此目录才能 import emr_field_ops）
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestModuleEntryPoint:
    def test_python_m_invocation(self, runs_dir: Path, run_id: str) -> None:
        """真实 subprocess 启动 `python -m emr_field_ops.export_tickets`"""
        _write_three_tickets(runs_dir, run_id)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.export_tickets",
                "--runs-dir",
                str(runs_dir),
                run_id,
                "--format",
                "csv",
            ],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),  # emr-field-ops/ 作为 cwd
            timeout=30,
        )
        assert result.returncode == 0, f"stderr={result.stderr}"
        assert "OK" in result.stdout
        assert "audit:" in result.stdout
        # CSV 文件实际生成
        csv_path = runs_dir / run_id / f"{DEFAULT_OUT_BASENAME}.csv"
        assert csv_path.exists()
        # audit.log 多了一行
        assert count_audit_lines(runs_dir, run_id) >= 1

    def test_python_m_invocation_fails_cleanly(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """subprocess 启动 + 无工单 → 退出码 1 + stderr 含错误信息"""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.export_tickets",
                "--runs-dir",
                str(runs_dir),
                run_id,
                "--format",
                "all",
            ],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            timeout=30,
        )
        assert result.returncode == 1
        assert "失败" in result.stderr or "暂无工单" in result.stderr