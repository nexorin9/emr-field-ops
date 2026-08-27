"""tests.test_run_summary — per-run 统计报表 CLI 单元测试（T31）

覆盖（按 task.json §31 步骤 4）：
  - 构造 8 条 hits（多 subsystem / 多 diff_type / 多 severity）+ 3 条 tickets
    （多 status）→ 跑 run_summary → 校验：
      (a) 5 个聚合维度（hits_by_subsystem / hits_by_diff_type / hits_by_severity
          / tickets_by_status / per_case_hit_count）字段完整；
      (b) JSON 顶层含 run_id + generated_at + summary；
      (c) CSV 长表列数 = 4（subsystem / diff_type / severity / count）+ UTF-8 BOM；
      (d) audit.log 行数 +1 且 action=RUN_SUMMARY，含 payload_hash；
      (e) 顶部 5 高频 case_id 在 audit payload.top_cases 中按命中数降序。
  - format=json / csv / all / 默认 4 种分支
  - run 目录不存在 / run 目录存在但无 hits 也无 tickets / 非法 format 报错
  - scan_runs_dir 函数直接调用（脱离 run_summary 包装，便于单测聚合逻辑）
  - 部分残缺 run（state.json 缺失 / hits 全空字段）仍能聚合，不抛错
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
from emr_field_ops.run_summary import (
    CSV_FIELDS,
    DEFAULT_OUT_BASENAME,
    RunSummaryError,
    _build_long_rows,
    main,
    run_summary,
    scan_runs_dir,
)


# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------


PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def runs_dir(tmp_path: Path) -> Path:
    """临时 RUNS_DIR（每次测试独立）"""
    runs = tmp_path / "runs"
    runs.mkdir()
    return runs


@pytest.fixture()
def run_id() -> str:
    return "r-2026-08-27-runsummary"


@pytest.fixture()
def eight_hits_and_three_tickets(
    runs_dir: Path, run_id: str
) -> Dict[str, Any]:
    """构造 8 条 hits（多 subsystem/diff_type/severity）+ 3 条 tickets

    设计：
      - 8 条 hits 覆盖：
          * 3 个 subsystem（emr_case首页 4 条 / emr_consent 2 条 / emr_order 2 条）
          * 3 种 diff_type（缺项 3 条 / 口径差 3 条 / 时间序冲突 2 条）
          * 3 种 severity（high 4 / mid 3 / low 1）
      - 3 条 tickets 覆盖 2 种 status（confirmed 2 / pending 1）
      - case_id 命中分布：
          DA-001: 3 hits（最高频）
          DA-002: 2 hits
          DA-003: 1 hit
          DA-004: 1 hit
          DA-005: 1 hit
    """
    run_dir = runs_dir / run_id
    hits_dir = run_dir / "hits"
    hits_dir.mkdir(parents=True, exist_ok=True)
    tickets_dir = run_dir / "tickets"
    tickets_dir.mkdir(parents=True, exist_ok=True)

    hits_payload = [
        # emr_case首页 (4 hits)
        {
            "run_id": run_id,
            "ts": "2026-08-27T10:00:00+00:00",
            "subsystem": "emr_case首页",
            "case_id": "DA-001",
            "field": "discharge_diagnosis_icd10",
            "actual": "Z0000",
            "expected": "Z00.00",
            "diff_type": "口径差",
            "rule_id": "首页-口径差-出院主诊断ICD10",
            "severity": "high",
        },
        {
            "run_id": run_id,
            "ts": "2026-08-27T10:00:01+00:00",
            "subsystem": "emr_case首页",
            "case_id": "DA-001",
            "field": "discharge_date",
            "actual": "2026-08-20",
            "expected": "2026-08-25",
            "diff_type": "时间序冲突",
            "rule_id": "首页-时间序-出院日期",
            "severity": "high",
        },
        {
            "run_id": run_id,
            "ts": "2026-08-27T10:00:02+00:00",
            "subsystem": "emr_case首页",
            "case_id": "DA-001",
            "field": "admission_date",
            "actual": None,
            "expected": "YYYY-MM-DD",
            "diff_type": "缺项",
            "rule_id": "首页-缺项-入院日期",
            "severity": "high",
        },
        {
            "run_id": run_id,
            "ts": "2026-08-27T10:00:03+00:00",
            "subsystem": "emr_case首页",
            "case_id": "DA-002",
            "field": "chief_complaint",
            "actual": None,
            "expected": "主诉文本",
            "diff_type": "缺项",
            "rule_id": "首页-缺项-主诉",
            "severity": "mid",
        },
        # emr_consent (2 hits)
        {
            "run_id": run_id,
            "ts": "2026-08-27T10:00:04+00:00",
            "subsystem": "emr_consent",
            "case_id": "DA-002",
            "field": "signature_status",
            "actual": "unsigned",
            "expected": "signed",
            "diff_type": "签字缺失",
            "rule_id": "consent-签字缺失-无签字记录",
            "severity": "high",
        },
        {
            "run_id": run_id,
            "ts": "2026-08-27T10:00:05+00:00",
            "subsystem": "emr_consent",
            "case_id": "DA-003",
            "field": "valid_until",
            "actual": "2026-07-01",
            "expected": "当前日期之后",
            "diff_type": "缺项",
            "rule_id": "consent-签字过期-valid_until过期",
            "severity": "mid",
        },
        # emr_order (2 hits)
        {
            "run_id": run_id,
            "ts": "2026-08-27T10:00:06+00:00",
            "subsystem": "emr_order",
            "case_id": "DA-004",
            "field": "order_time",
            "actual": "2026-08-26T10:00:00",
            "expected": "2026-08-25 至 2026-08-25",
            "diff_type": "时间序冲突",
            "rule_id": "order-时间序-医嘱时间反向",
            "severity": "mid",
        },
        {
            "run_id": run_id,
            "ts": "2026-08-27T10:00:07+00:00",
            "subsystem": "emr_order",
            "case_id": "DA-005",
            "field": "order_signature",
            "actual": None,
            "expected": "医师签字",
            "diff_type": "签字缺失",
            "rule_id": "order-签字缺失-无医嘱签字",
            "severity": "low",
        },
    ]

    # 写 hits（按 subsystem 分文件）
    hits_by_sub: Dict[str, List[Dict[str, Any]]] = {}
    for h in hits_payload:
        hits_by_sub.setdefault(h["subsystem"], []).append(h)
    for sub, items in hits_by_sub.items():
        path = hits_dir / f"{sub}.jsonl"
        with path.open("w", encoding="utf-8") as fp:
            for it in items:
                fp.write(json.dumps(it, ensure_ascii=False) + "\n")

    # 写 3 条 tickets
    tickets_payload = [
        {
            "ticket_id": "T-rs-001",
            "run_id": run_id,
            "case_id": "DA-001",
            "department": "呼吸内科",
            "owner_doctor_id": "D100245",
            "items": [],
            "status": "confirmed",
            "created_at": "2026-08-27T10:30:00+00:00",
            "confirmed_by": "director-D100245",
            "confirmed_at": "2026-08-27T10:31:00+00:00",
        },
        {
            "ticket_id": "T-rs-002",
            "run_id": run_id,
            "case_id": "DA-002",
            "department": "心内科",
            "owner_doctor_id": "D100246",
            "items": [],
            "status": "confirmed",
            "created_at": "2026-08-27T10:31:00+00:00",
            "confirmed_by": "director-D100246",
            "confirmed_at": "2026-08-27T10:32:00+00:00",
        },
        {
            "ticket_id": "T-rs-003",
            "run_id": run_id,
            "case_id": "DA-003",
            "department": "消化内科",
            "owner_doctor_id": "D100247",
            "items": [],
            "status": "pending",
            "created_at": "2026-08-27T10:32:00+00:00",
            "confirmed_by": None,
            "confirmed_at": None,
        },
    ]
    for t in tickets_payload:
        path = tickets_dir / f"{t['ticket_id']}.json"
        path.write_text(
            json.dumps(t, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # 写 state.json
    state = {
        "run_id": run_id,
        "status": "done",
        "subsystems": ["emr_case首页", "emr_consent", "emr_order"],
        "ids": ["DA-001", "DA-002", "DA-003", "DA-004", "DA-005"],
        "total_cases": 15,
        "started_at": "2026-08-27T10:00:00+00:00",
        "finished_at": "2026-08-27T10:00:30+00:00",
        "hits_total": 8,
        "failed_subsystems": [],
    }
    (run_dir / "state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return {
        "hits": hits_payload,
        "tickets": tickets_payload,
        "state": state,
    }


# ---------------------------------------------------------------------------
# TestScanRunsDir —— 聚合函数（脱离 run_summary 包装）
# ---------------------------------------------------------------------------


class TestScanRunsDir:
    def test_returns_all_5_dimensions(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """scan_runs_dir 返回 5 维度 + run_status + hits_total + tickets_total"""
        summary = scan_runs_dir(runs_dir, run_id)
        assert summary["run_status"] == "done"
        assert summary["hits_total"] == 8
        assert summary["tickets_total"] == 3
        assert set(summary.keys()) == {
            "run_status",
            "hits_total",
            "tickets_total",
            "hits_by_subsystem",
            "hits_by_diff_type",
            "hits_by_severity",
            "tickets_by_status",
            "per_case_hit_count",
        }

    def test_hits_by_subsystem_counts(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """hits_by_subsystem 计数正确（4/2/2）"""
        summary = scan_runs_dir(runs_dir, run_id)
        assert summary["hits_by_subsystem"] == {
            "emr_case首页": 4,
            "emr_consent": 2,
            "emr_order": 2,
        }

    def test_hits_by_diff_type_counts(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """hits_by_diff_type 计数正确（缺项 3 / 口径差 1 / 时间序冲突 2 / 签字缺失 2）"""
        summary = scan_runs_dir(runs_dir, run_id)
        assert summary["hits_by_diff_type"] == {
            "缺项": 3,
            "口径差": 1,
            "签字缺失": 2,
            "时间序冲突": 2,
        }

    def test_hits_by_severity_counts(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """hits_by_severity 计数正确（high 4 / mid 3 / low 1）"""
        summary = scan_runs_dir(runs_dir, run_id)
        assert summary["hits_by_severity"] == {
            "high": 4,
            "mid": 3,
            "low": 1,
        }

    def test_tickets_by_status_counts(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """tickets_by_status 计数正确（confirmed 2 / pending 1）"""
        summary = scan_runs_dir(runs_dir, run_id)
        assert summary["tickets_by_status"] == {
            "confirmed": 2,
            "pending": 1,
        }

    def test_per_case_hit_count_top_cases(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """per_case_hit_count 按 case_id 聚合（DA-001 最高频 3 hits）"""
        summary = scan_runs_dir(runs_dir, run_id)
        assert summary["per_case_hit_count"] == {
            "DA-001": 3,
            "DA-002": 2,
            "DA-003": 1,
            "DA-004": 1,
            "DA-005": 1,
        }

    def test_missing_state_returns_missing_status(self, runs_dir, run_id):
        """state.json 缺失 → run_status = 'missing'（不抛错）"""
        run_dir = runs_dir / run_id
        (run_dir / "hits").mkdir(parents=True)
        (run_dir / "tickets").mkdir(parents=True)

        summary = scan_runs_dir(runs_dir, run_id)
        assert summary["run_status"] == "missing"
        assert summary["hits_total"] == 0
        assert summary["tickets_total"] == 0


# ---------------------------------------------------------------------------
# TestRunSummary —— 主流程
# ---------------------------------------------------------------------------


class TestRunSummary:
    def test_json_format(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """format=json → 写 .json + audit +1"""
        before_lines = count_audit_lines(runs_dir, run_id)

        result = run_summary(
            runs_dir=runs_dir,
            run_id=run_id,
            out_basename="smry_json",
            fmt="json",
        )

        assert result["run_id"] == run_id
        assert set(result["files"].keys()) == {"json"}
        json_path = Path(result["files"]["json"])
        assert json_path.exists()

        # JSON 内容校验
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        assert payload["run_id"] == run_id
        assert "generated_at" in payload
        assert payload["hits_total"] == 8
        assert payload["tickets_total"] == 3
        assert payload["run_status"] == "done"
        # 5 维度完整
        for key in (
            "hits_by_subsystem",
            "hits_by_diff_type",
            "hits_by_severity",
            "tickets_by_status",
            "per_case_hit_count",
        ):
            assert key in payload

        # audit.log 行数 +1
        after_lines = count_audit_lines(runs_dir, run_id)
        assert after_lines == before_lines + 1

    def test_csv_format(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """format=csv → 写 .csv（4 列 + UTF-8 BOM）"""
        result = run_summary(
            runs_dir=runs_dir,
            run_id=run_id,
            out_basename="smry_csv",
            fmt="csv",
        )

        assert set(result["files"].keys()) == {"csv"}
        csv_path = Path(result["files"]["csv"])
        assert csv_path.exists()

        # CSV 头部校验（UTF-8 BOM）
        raw = csv_path.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf"), "CSV 必须 UTF-8 BOM"
        text = raw.decode("utf-8-sig")
        reader = csv.DictReader(text.splitlines())
        rows = list(reader)
        # 列数 = 4
        assert reader.fieldnames == CSV_FIELDS
        assert reader.fieldnames == [
            "subsystem",
            "diff_type",
            "severity",
            "count",
        ]
        # 至少 1 行
        assert len(rows) >= 1

    def test_all_format_writes_both(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """format=all → 同时输出 json + csv + rows_written > 0"""
        result = run_summary(
            runs_dir=runs_dir,
            run_id=run_id,
            out_basename="smry_all",
            fmt="all",
        )
        assert set(result["files"].keys()) == {"json", "csv"}
        assert result["rows_written"] >= 1
        assert Path(result["files"]["json"]).exists()
        assert Path(result["files"]["csv"]).exists()

    def test_audit_payload_includes_top_cases(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """audit payload.top_cases 含按命中数降序的 top 5 case_id"""
        result = run_summary(
            runs_dir=runs_dir,
            run_id=run_id,
            out_basename="smry_audit",
            fmt="json",
        )
        audit_record = result["audit_record"]
        assert audit_record["action"] == "RUN_SUMMARY"
        assert audit_record["run_id"] == run_id
        assert audit_record["payload_hash"].startswith("sha256:")
        assert len(audit_record["payload_hash"]) == len("sha256:") + 64

        payload = audit_record["payload"]
        assert payload["hits_total"] == 8
        assert payload["tickets_total"] == 3
        assert payload["format"] == "json"
        # top_cases 是按命中数降序的 list[tuple]
        top_cases = payload["top_cases"]
        assert isinstance(top_cases, list)
        # 第一名应该是 DA-001（3 hits）
        assert top_cases[0][0] == "DA-001"
        assert top_cases[0][1] == 3
        # 排序验证：每对 (case_id, count)，count 单调不增
        counts = [c for _, c in top_cases]
        assert counts == sorted(counts, reverse=True)

    def test_audit_log_writes_correct_action(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """audit.log 中 action = RUN_SUMMARY"""
        run_summary(
            runs_dir=runs_dir,
            run_id=run_id,
            out_basename="smry_auditaction",
            fmt="json",
        )
        lines = read_audit_lines(runs_dir, run_id)
        run_summary_lines = [
            ln for ln in lines if ln.get("action") == AuditAction.RUN_SUMMARY.value
        ]
        assert len(run_summary_lines) == 1
        assert run_summary_lines[0]["run_id"] == run_id

    def test_invalid_format_raises(self, runs_dir, run_id):
        """非法 format 抛 RunSummaryError"""
        with pytest.raises(RunSummaryError, match="非法 format"):
            run_summary(
                runs_dir=runs_dir,
                run_id=run_id,
                fmt="xml",
            )

    def test_missing_run_dir_raises(self, runs_dir):
        """run 目录不存在 → 抛 RunSummaryError"""
        with pytest.raises(RunSummaryError, match="run 目录不存在"):
            run_summary(
                runs_dir=runs_dir,
                run_id="r-does-not-exist",
            )

    def test_empty_run_raises(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """run 目录存在但 hits + tickets 都为空 → 抛 RunSummaryError"""
        # 清空 hits 和 tickets 但保留 run 目录
        run_dir = runs_dir / run_id
        for f in (run_dir / "hits").glob("*"):
            f.unlink()
        for f in (run_dir / "tickets").glob("*"):
            f.unlink()

        with pytest.raises(RunSummaryError, match="暂无任何命中或工单"):
            run_summary(runs_dir=runs_dir, run_id=run_id)


# ---------------------------------------------------------------------------
# TestBuildLongRows —— CSV 长表生成
# ---------------------------------------------------------------------------


class TestBuildLongRows:
    def test_long_rows_unique_subsystem_diff_type_severity(self):
        """长表 (subsystem, diff_type, severity) 唯一"""
        summary = {
            "hits_by_subsystem": {"emr_case首页": 4, "emr_consent": 2},
            "hits_by_diff_type": {"缺项": 3, "口径差": 1, "签字缺失": 2},
            "hits_by_severity": {"high": 4, "mid": 3, "low": 1},
        }
        rows = _build_long_rows(summary)
        # 每行 4 列
        for row in rows:
            assert set(row.keys()) == {"subsystem", "diff_type", "severity", "count"}
            assert isinstance(row["count"], int)
        # 按 subsystem/diff_type/severity 排序
        keys = [(r["subsystem"], r["diff_type"], r["severity"]) for r in rows]
        assert keys == sorted(keys)
        # 至少含 case_header 子系统的行
        subsystems = {r["subsystem"] for r in rows}
        assert "emr_case首页" in subsystems


# ---------------------------------------------------------------------------
# TestCliMain —— argparse CLI 端点
# ---------------------------------------------------------------------------


class TestCliMain:
    def test_main_end_to_end(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """python -m emr_field_ops.run_summary 端到端 → exit 0 + 文件落盘"""
        out_basename = "smry_cli"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.run_summary",
                run_id,
                "--out",
                out_basename,
                "--format",
                "all",
                "--runs-dir",
                str(runs_dir),
                "--actor",
                "smoke-test",
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, (
            f"stderr: {result.stderr}\nstdout: {result.stdout}"
        )
        # stdout 含 OK + summary 摘要
        assert "[run_summary] OK" in result.stdout
        assert f"run_id={run_id}" in result.stdout
        assert "hits_total=8" in result.stdout
        assert "tickets_total=3" in result.stdout
        assert "run_status=done" in result.stdout
        # 文件落盘
        assert (runs_dir / run_id / f"{out_basename}.json").exists()
        assert (runs_dir / run_id / f"{out_basename}.csv").exists()

    def test_main_invalid_format_returns_2(self, runs_dir):
        """非法 format → argparse 拒绝（exit 2）+ stderr 含 invalid choice

        注意：argparse ``choices`` 校验在解析阶段触发，返回 exit code 2（argparse
        错误），不是 exit 1（业务错误）。这是与 main.py / export_tickets 等
        同款行为，区别于「format 不被 choices 接受」（如未来增 fmt 时）。
        """
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.run_summary",
                "r-anything",
                "--format",
                "xml",
                "--runs-dir",
                str(runs_dir),
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 2
        assert "invalid choice" in result.stderr

    def test_main_missing_run_returns_1(self, runs_dir):
        """run 不存在 → exit 1"""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.run_summary",
                "r-nonexistent-xyz",
                "--runs-dir",
                str(runs_dir),
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert "失败" in result.stderr

    def test_main_default_format_is_all(
        self, runs_dir, run_id, eight_hits_and_three_tickets
    ):
        """未传 --format → 默认 all（同时输出 json + csv）"""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.run_summary",
                run_id,
                "--runs-dir",
                str(runs_dir),
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        # 默认 basename = "summary"
        assert (runs_dir / run_id / "summary.json").exists()
        assert (runs_dir / run_id / "summary.csv").exists()