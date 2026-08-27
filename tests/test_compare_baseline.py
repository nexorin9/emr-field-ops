"""tests.test_compare_baseline — Excel 台账 vs EMR 巡检 hits 差异对照 CLI 单元测试（T21）

覆盖（task.json §21 步骤 2）：
  - 构造 baseline xlsx 3 行 + 巡检 hits 4 行 → 跑 compare → 输出 diff 含
    both / crawler_only / baseline_only 三类
  - audit 写入 +1 + COMPARE_BASELINE action + counts + payload_hash
  - CSV 字段顺序与 spec §2.2 + UTF-8 BOM + source 列分类正确
  - 中文/英文列名兼容（病案号/字段/期望值/当前值）
  - 缺必填列 / 空 baseline / 空 hits 报错
  - argparse main() 端到端 + subprocess ``python -m`` 验证
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from openpyxl import Workbook

from emr_field_ops.audit import AuditAction, count_audit_lines, read_audit_lines
from emr_field_ops.compare_baseline import (
    CSV_FIELDS,
    DEFAULT_OUT_BASENAME,
    SOURCE_BASELINE_ONLY,
    SOURCE_BOTH,
    SOURCE_CRAWLER_ONLY,
    CompareBaselineError,
    _build_diff_rows,
    _baseline_key,
    _hit_key,
    _read_baseline_xlsx,
    _read_crawler_hits,
    _write_diff_csv,
    compare_baseline,
    main,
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
    return "r-2026-08-27-cmp"


def _make_hit(
    case_id: str,
    field: str,
    *,
    subsystem: str = "emr_case首页",
    actual: Any = None,
    expected: str = "规范值",
    diff_type: str = "缺项",
    rule_id: str = "首页-缺项-test",
    severity: str = "high",
    message: str = "",
    run_id: str = "r-2026-08-27-cmp",
) -> Dict[str, Any]:
    """构造测试用 hit dict（与 T6/T10 核对器落盘字段一致）"""
    return {
        "run_id": run_id,
        "ts": "2026-08-27T14:29:34+00:00",
        "subsystem": subsystem,
        "case_id": case_id,
        "field": field,
        "actual": actual,
        "expected": expected,
        "diff_type": diff_type,
        "rule_id": rule_id,
        "severity": severity,
        "message": message,
    }


def _write_hits_jsonl(
    runs_dir: Path, run_id: str, hits: List[Dict[str, Any]]
) -> Path:
    """把命中事件写入 runs/<run_id>/hits/emr_case首页.jsonl"""
    hits_dir = runs_dir / run_id / "hits"
    hits_dir.mkdir(parents=True, exist_ok=True)
    path = hits_dir / "emr_case首页.jsonl"
    lines = []
    for h in hits:
        lines.append(json.dumps(h, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_baseline_xlsx(
    rows: List[Dict[str, Any]],
    path: Path,
    *,
    headers: List[str] | None = None,
) -> Path:
    """构造 baseline xlsx（默认英文列名；测试可传入中文列名验证兼容）"""
    wb = Workbook()
    ws = wb.active
    if headers is None:
        headers = [
            "case_id",
            "field",
            "subsystem",
            "expected",
            "actual",
            "severity",
            "diff_type",
            "rule_id",
            "message",
        ]
    ws.append(headers)
    for r in rows:
        ws.append([r.get(h, "") for h in headers])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def _four_crawler_hits() -> List[Dict[str, Any]]:
    """构造 4 条巡检命中（覆盖 both / crawler_only / both / baseline_only 来源）"""
    return [
        # (DA001, discharge_diagnosis_icd10) → 出现在 baseline → both
        _make_hit(
            "DA2026000001",
            "discharge_diagnosis_icd10",
            actual="Z0000",
            expected="Z00.00",
            diff_type="口径差",
            rule_id="首页-口径差-出院主诊断ICD10",
            message="ICD-10 精度不一致",
        ),
        # (DA002, admission_date) → 出现在 baseline → both
        _make_hit(
            "DA2026000002",
            "admission_date",
            actual=None,
            expected="2026-08-01",
            diff_type="缺项",
            rule_id="首页-缺项-入院日期",
            message="入院日期缺失",
        ),
        # (DA003, discharge_date) → 不在 baseline → crawler_only
        _make_hit(
            "DA2026000003",
            "discharge_date",
            actual="2026-08-15",
            expected="2026-08-14",
            diff_type="时间序冲突",
            rule_id="首页-时间序-出院日期早于入院日期",
            message="出院日期早于入院日期",
        ),
        # (DA004, signature_status) → 出现在 baseline → both
        _make_hit(
            "DA2026000004",
            "signature_status",
            actual="未签字",
            expected="已签字",
            diff_type="签字缺失",
            rule_id="首页-签字缺失-首页签字",
            message="首页缺医师签字",
        ),
    ]


def _three_baseline_rows() -> List[Dict[str, Any]]:
    """构造 3 条 baseline 台账行（覆盖 both / both / baseline_only）"""
    return [
        # (DA001, discharge_diagnosis_icd10) → 巡检也有 → both
        {
            "case_id": "DA2026000001",
            "field": "discharge_diagnosis_icd10",
            "subsystem": "emr_case首页",
            "expected": "Z00.00",
            "actual": "Z0000",
            "severity": "high",
            "diff_type": "口径差",
            "rule_id": "台账-口径差-ICD10",
            "message": "台账已记录此差异",
        },
        # (DA002, admission_date) → 巡检也有 → both
        {
            "case_id": "DA2026000002",
            "field": "admission_date",
            "subsystem": "emr_case首页",
            "expected": "2026-08-01",
            "actual": "",
            "severity": "high",
            "diff_type": "缺项",
            "rule_id": "台账-缺项-入院日期",
            "message": "台账已记录此差异",
        },
        # (DA099, version_no) → 巡检没有 → baseline_only
        {
            "case_id": "DA2026000099",
            "field": "version_no",
            "subsystem": "emr_case首页",
            "expected": "v3",
            "actual": "v1",
            "severity": "medium",
            "diff_type": "版本不一致",
            "rule_id": "台账-版本不一致-首页版本号",
            "message": "台账记录 v1 应升级到 v3",
        },
    ]


# ---------------------------------------------------------------------------
# 工具函数：_hit_key / _baseline_key
# ---------------------------------------------------------------------------


class TestKeys:
    def test_hit_key_format(self) -> None:
        hit = _make_hit("DA001", "admission_date")
        assert _hit_key(hit) == "DA001|admission_date"

    def test_baseline_key_format(self) -> None:
        rec = {"case_id": "DA002", "field": "discharge_date"}
        assert _baseline_key(rec) == "DA002|discharge_date"

    def test_keys_match_across_sources(self) -> None:
        hit = _make_hit("DA001", "field_X")
        rec = {"case_id": "DA001", "field": "field_X"}
        assert _hit_key(hit) == _baseline_key(rec)


# ---------------------------------------------------------------------------
# 单元测试：_read_crawler_hits
# ---------------------------------------------------------------------------


class TestReadCrawlerHits:
    def test_reads_all_hits_from_jsonl(self, runs_dir: Path, run_id: str) -> None:
        hits = _four_crawler_hits()
        _write_hits_jsonl(runs_dir, run_id, hits)
        loaded = _read_crawler_hits(runs_dir, run_id)
        assert len(loaded) == 4

    def test_returns_empty_when_no_hits_dir(
        self, runs_dir: Path, run_id: str
    ) -> None:
        # hits 目录不存在 → 空列表
        assert _read_crawler_hits(runs_dir, run_id) == []

    def test_skips_corrupted_jsonl_lines(
        self, runs_dir: Path, run_id: str
    ) -> None:
        hits_dir = runs_dir / run_id / "hits"
        hits_dir.mkdir(parents=True, exist_ok=True)
        path = hits_dir / "case_header.jsonl"
        path.write_text(
            json.dumps(_make_hit("DA001", "f1"), ensure_ascii=False)
            + "\n"
            + "{not-json\n"
            + json.dumps(_make_hit("DA002", "f2"), ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        loaded = _read_crawler_hits(runs_dir, run_id)
        assert len(loaded) == 2

    def test_skips_non_dict_jsonl_lines(
        self, runs_dir: Path, run_id: str
    ) -> None:
        hits_dir = runs_dir / run_id / "hits"
        hits_dir.mkdir(parents=True, exist_ok=True)
        path = hits_dir / "case_header.jsonl"
        path.write_text(
            "[1,2,3]\n"
            + json.dumps(_make_hit("DA001", "f1"), ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        loaded = _read_crawler_hits(runs_dir, run_id)
        assert len(loaded) == 1

    def test_reads_multiple_subsystem_files(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """多个 subsystem 的 JSONL 都读"""
        hits_dir = runs_dir / run_id / "hits"
        hits_dir.mkdir(parents=True, exist_ok=True)
        (hits_dir / "emr_case首页.jsonl").write_text(
            json.dumps(_make_hit("DA001", "f1"), ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (hits_dir / "emr_consent.jsonl").write_text(
            json.dumps(
                _make_hit("DA002", "f2", subsystem="emr_consent"),
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        loaded = _read_crawler_hits(runs_dir, run_id)
        assert len(loaded) == 2


# ---------------------------------------------------------------------------
# 单元测试：_read_baseline_xlsx
# ---------------------------------------------------------------------------


class TestReadBaselineXlsx:
    def test_reads_english_headers(self, tmp_path: Path) -> None:
        rows = _three_baseline_rows()
        xlsx = _make_baseline_xlsx(rows, tmp_path / "baseline.xlsx")
        loaded = _read_baseline_xlsx(xlsx)
        assert len(loaded) == 3
        assert loaded[0]["case_id"] == "DA2026000001"

    def test_reads_chinese_headers(self, tmp_path: Path) -> None:
        rows = [
            {
                "病案号": "DA001",
                "字段": "discharge_date",
                "子系统": "emr_case首页",
                "期望值": "2026-08-14",
                "当前值": "2026-08-15",
                "严重度": "high",
                "差异类型": "时间序冲突",
                "规则ID": "首页-时间序",
                "备注": "出院日期早于入院",
            },
        ]
        xlsx = _make_baseline_xlsx(
            rows,
            tmp_path / "baseline_zh.xlsx",
            headers=[
                "病案号",
                "字段",
                "子系统",
                "期望值",
                "当前值",
                "严重度",
                "差异类型",
                "规则ID",
                "备注",
            ],
        )
        loaded = _read_baseline_xlsx(xlsx)
        assert len(loaded) == 1
        # 中文列名映射到英文
        assert loaded[0]["case_id"] == "DA001"
        assert loaded[0]["field"] == "discharge_date"
        assert loaded[0]["expected"] == "2026-08-14"
        assert loaded[0]["actual"] == "2026-08-15"

    def test_raises_on_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(CompareBaselineError, match="baseline xlsx 不存在"):
            _read_baseline_xlsx(tmp_path / "nonexistent.xlsx")

    def test_raises_on_missing_required_column(self, tmp_path: Path) -> None:
        xlsx = tmp_path / "bad.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.append(["foo", "bar"])  # 缺少 case_id / field
        ws.append(["x", "y"])
        wb.save(xlsx)
        with pytest.raises(
            CompareBaselineError, match="缺少必填列 case_id / field"
        ):
            _read_baseline_xlsx(xlsx)

    def test_skips_rows_missing_case_id_or_field(
        self, tmp_path: Path
    ) -> None:
        rows = [
            {"case_id": "DA001", "field": "f1"},
            {"case_id": "DA002", "field": ""},  # field 空 → 跳过
            {"case_id": "", "field": "f3"},  # case_id 空 → 跳过
            {"case_id": "", "field": ""},  # 全空 → 跳过
        ]
        xlsx = _make_baseline_xlsx(rows, tmp_path / "bl.xlsx")
        loaded = _read_baseline_xlsx(xlsx)
        assert len(loaded) == 1
        assert loaded[0]["case_id"] == "DA001"


# ---------------------------------------------------------------------------
# 单元测试：_build_diff_rows（核心对比逻辑）
# ---------------------------------------------------------------------------


class TestBuildDiffRows:
    def test_classifies_into_three_sources(
        self, runs_dir: Path, run_id: str
    ) -> None:
        crawler_hits = _four_crawler_hits()  # 4 条
        baseline_rows = _three_baseline_rows()  # 3 条
        diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
        # DA001/DA002 → both（2）
        # DA003/discharge_date + DA004/signature_status → crawler_only（2）
        # DA099/version_no → baseline_only（1）
        # 总计 5 条
        assert len(diffs) == 5
        sources = {d["source"] for d in diffs}
        assert sources == {
            SOURCE_BOTH,
            SOURCE_CRAWLER_ONLY,
            SOURCE_BASELINE_ONLY,
        }

    def test_source_both_merges_hit_and_baseline(
        self, runs_dir: Path, run_id: str
    ) -> None:
        crawler_hits = [_four_crawler_hits()[0]]  # DA001/ICD10
        baseline_rows = [_three_baseline_rows()[0]]  # DA001/ICD10
        diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
        assert len(diffs) == 1
        d = diffs[0]
        assert d["source"] == SOURCE_BOTH
        # 巡检字段优先（actual 来自巡检，因为台账 actual 是 "Z0000"，巡检也是）
        assert d["actual"] == "Z0000"
        assert d["expected"] == "Z00.00"
        assert d["rule_id"] == "首页-口径差-出院主诊断ICD10"
        assert d["diff_type"] == "口径差"

    def test_source_crawler_only_uses_crawler_fields(
        self, runs_dir: Path, run_id: str
    ) -> None:
        crawler_hits = [_four_crawler_hits()[2]]  # DA003/discharge_date
        baseline_rows = []  # 台账无
        diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
        assert len(diffs) == 1
        d = diffs[0]
        assert d["source"] == SOURCE_CRAWLER_ONLY
        assert d["case_id"] == "DA2026000003"
        assert d["actual"] == "2026-08-15"
        assert d["expected"] == "2026-08-14"

    def test_source_baseline_only_uses_baseline_fields(
        self, runs_dir: Path, run_id: str
    ) -> None:
        crawler_hits = []
        baseline_rows = [_three_baseline_rows()[2]]  # DA099/version_no
        diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
        assert len(diffs) == 1
        d = diffs[0]
        assert d["source"] == SOURCE_BASELINE_ONLY
        assert d["case_id"] == "DA2026000099"
        assert d["field"] == "version_no"
        assert d["expected"] == "v3"
        assert d["actual"] == "v1"
        # baseline_only 行必须带「需人工复核」标记
        assert "人工复核" in d["message"]
        # baseline 的 message + 后缀
        assert "台账记录 v1 应升级到 v3" in d["message"]

    def test_source_baseline_only_default_message(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """baseline 行无 message → 默认提示信息"""
        crawler_hits = []
        baseline_rows = [
            {
                "case_id": "DA099",
                "field": "f1",
                "expected": "v",
                "actual": "w",
            }
        ]
        diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
        assert len(diffs) == 1
        assert diffs[0]["source"] == SOURCE_BASELINE_ONLY
        assert "需人工复核" in diffs[0]["message"]
        assert diffs[0]["diff_type"] == "台账独有条目"

    def test_handles_null_actual(self, runs_dir: Path, run_id: str) -> None:
        """巡检命中 actual=None → diff 行 actual 为空串（非 'None'）"""
        hits = [_make_hit("DA001", "f1", actual=None)]
        baseline = [{"case_id": "DA001", "field": "f1", "expected": "v"}]
        diffs = _build_diff_rows(hits, baseline, run_id)
        assert len(diffs) == 1
        assert diffs[0]["actual"] == ""  # None → ""
        assert "None" not in diffs[0]["actual"]

    def test_sorts_by_source_then_case_id_then_field(
        self, runs_dir: Path, run_id: str
    ) -> None:
        crawler_hits = _four_crawler_hits()
        baseline_rows = _three_baseline_rows()
        diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
        # 排序：both (2) → crawler_only (2) → baseline_only (1)
        assert diffs[0]["source"] == "both"
        assert diffs[1]["source"] == "both"
        assert diffs[2]["source"] == "crawler_only"
        assert diffs[3]["source"] == "crawler_only"
        assert diffs[4]["source"] == "baseline_only"
        # both 内部按 case_id 升序
        both_case_ids = [d["case_id"] for d in diffs if d["source"] == "both"]
        assert both_case_ids == sorted(both_case_ids)
        # crawler_only 内部按 case_id 升序
        co_case_ids = [
            d["case_id"] for d in diffs if d["source"] == "crawler_only"
        ]
        assert co_case_ids == sorted(co_case_ids)

    def test_returns_empty_when_no_overlap_and_no_unique(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """完全无 key 重叠 → 但 actually 仍会有 source 分类（crawler_only + baseline_only）"""
        crawler_hits = [_make_hit("DA_A", "f1")]
        baseline_rows = [{"case_id": "DA_B", "field": "f2"}]
        diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
        assert len(diffs) == 2
        sources = sorted(d["source"] for d in diffs)
        assert sources == ["baseline_only", "crawler_only"]

    def test_run_id_is_set_on_every_row(
        self, runs_dir: Path, run_id: str
    ) -> None:
        crawler_hits = _four_crawler_hits()
        baseline_rows = _three_baseline_rows()
        diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
        for d in diffs:
            assert d["run_id"] == run_id


# ---------------------------------------------------------------------------
# 单元测试：_write_diff_csv
# ---------------------------------------------------------------------------


class TestWriteDiffCsv:
    def test_csv_has_utf8_bom(self, tmp_path: Path) -> None:
        diffs = [
            {
                "run_id": "r-1",
                "case_id": "DA001",
                "subsystem": "emr_case首页",
                "field": "f1",
                "source": "both",
                "actual": "Z0000",
                "expected": "Z00.00",
                "rule_id": "首页-口径差",
                "diff_type": "口径差",
                "severity": "high",
                "message": "",
            }
        ]
        path = tmp_path / "out.csv"
        _write_diff_csv(path, diffs)
        raw = path.read_bytes()
        assert raw[:3] == b"\xef\xbb\xbf"

    def test_csv_header_matches_field_order(self, tmp_path: Path) -> None:
        diffs = []
        path = tmp_path / "out.csv"
        _write_diff_csv(path, diffs)
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            reader = csv.reader(fp)
            header = next(reader)
        assert header == CSV_FIELDS

    def test_csv_returns_total_rows_count(self, tmp_path: Path) -> None:
        diffs = [{"case_id": f"DA{i:03d}", "field": "f", "source": "both"}
                 for i in range(3)]
        for d in diffs:
            d.update({k: "" for k in CSV_FIELDS if k not in d})
        path = tmp_path / "out.csv"
        rows = _write_diff_csv(path, diffs)
        assert rows == 1 + 3  # header + 3 行

    def test_csv_writes_all_rows(self, tmp_path: Path) -> None:
        diffs = [
            {
                "run_id": "r-1",
                "case_id": "DA001",
                "subsystem": "emr_case首页",
                "field": "f1",
                "source": "both",
                "actual": "a",
                "expected": "b",
                "rule_id": "r1",
                "diff_type": "口径差",
                "severity": "high",
                "message": "m1",
            },
            {
                "run_id": "r-1",
                "case_id": "DA002",
                "subsystem": "emr_case首页",
                "field": "f2",
                "source": "crawler_only",
                "actual": "c",
                "expected": "d",
                "rule_id": "r2",
                "diff_type": "缺项",
                "severity": "medium",
                "message": "m2",
            },
        ]
        path = tmp_path / "out.csv"
        _write_diff_csv(path, diffs)
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            rows = list(csv.DictReader(fp))
        assert len(rows) == 2
        assert rows[0]["source"] == "both"
        assert rows[1]["source"] == "crawler_only"


# ---------------------------------------------------------------------------
# 集成测试：compare_baseline 主流程
# ---------------------------------------------------------------------------


class TestCompareBaselineMain:
    def test_compare_writes_diff_csv(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        result = compare_baseline(
            runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx
        )
        assert result["run_id"] == run_id
        assert Path(result["csv_path"]).exists()
        assert result["rows_written"] == 1 + 5  # header + 5 diff 行

    def test_compare_counts_classification(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        result = compare_baseline(
            runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx
        )
        counts = result["counts"]
        # 2 both (DA001/DA002), 2 crawler_only (DA003/DA004),
        # 1 baseline_only (DA099)
        assert counts[SOURCE_BOTH] == 2
        assert counts[SOURCE_CRAWLER_ONLY] == 2
        assert counts[SOURCE_BASELINE_ONLY] == 1

    def test_compare_writes_audit_log(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        before = count_audit_lines(runs_dir, run_id)
        compare_baseline(
            runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx, actor="cli-test"
        )
        after = count_audit_lines(runs_dir, run_id)
        assert after == before + 1

    def test_compare_audit_payload_includes_counts(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        compare_baseline(
            runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx, actor="cli-test"
        )
        lines = read_audit_lines(runs_dir, run_id)
        assert len(lines) == 1
        rec = lines[0]
        assert rec["actor"] == "cli-test"
        assert rec["action"] == AuditAction.COMPARE_BASELINE.value
        assert rec["run_id"] == run_id
        # payload 字段
        assert "counts" in rec["payload"]
        assert rec["payload"]["crawler_hits_count"] == 4
        assert rec["payload"]["baseline_rows_count"] == 3
        assert rec["payload"]["rows_written"] == 1 + 5
        assert "baseline_path" in rec["payload"]
        # payload_hash
        assert rec["payload_hash"].startswith("sha256:")
        assert len(rec["payload_hash"]) == len("sha256:") + 64

    def test_compare_raises_when_no_hits(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        # 没有 hits
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        with pytest.raises(CompareBaselineError, match="暂无巡检命中"):
            compare_baseline(
                runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx
            )

    def test_compare_raises_when_no_baseline_rows(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        # baseline xlsx 空（只有 header）
        wb = Workbook()
        ws = wb.active
        ws.append(["case_id", "field"])
        xlsx = tmp_path / "empty.xlsx"
        wb.save(xlsx)
        with pytest.raises(CompareBaselineError, match="baseline xlsx 为空"):
            compare_baseline(
                runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx
            )

    def test_compare_raises_when_baseline_missing_required_col(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        wb = Workbook()
        ws = wb.active
        ws.append(["foo", "bar"])
        ws.append(["x", "y"])
        xlsx = tmp_path / "bad.xlsx"
        wb.save(xlsx)
        with pytest.raises(CompareBaselineError, match="缺少必填列"):
            compare_baseline(
                runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx
            )

    def test_compare_with_custom_out_basename(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        result = compare_baseline(
            runs_dir=runs_dir,
            run_id=run_id,
            baseline_path=xlsx,
            out_basename="custom_diff",
        )
        assert result["csv_path"].endswith("custom_diff.csv")
        assert Path(result["csv_path"]).exists()

    def test_compare_default_out_basename(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        result = compare_baseline(
            runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx
        )
        assert result["csv_path"].endswith(f"{DEFAULT_OUT_BASENAME}.csv")

    def test_compare_with_chinese_baseline_headers(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        """baseline xlsx 用中文列名（病案号/字段/期望值）应正确映射"""
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        rows = [
            {
                "病案号": "DA2026000001",
                "字段": "discharge_diagnosis_icd10",
                "期望值": "Z00.00",
                "当前值": "Z0000",
                "子系统": "emr_case首页",
            },
            {
                "病案号": "DA2026000099",
                "字段": "version_no",
                "期望值": "v3",
                "当前值": "v1",
                "子系统": "emr_case首页",
            },
        ]
        xlsx = _make_baseline_xlsx(
            rows,
            tmp_path / "bl_zh.xlsx",
            headers=[
                "病案号",
                "字段",
                "期望值",
                "当前值",
                "子系统",
            ],
        )
        result = compare_baseline(
            runs_dir=runs_dir, run_id=run_id, baseline_path=xlsx
        )
        # 实际：DA001/both, DA002/crawler_only（baseline 没 DA002）,
        #       DA003/crawler_only, DA004/crawler_only, DA099/baseline_only
        counts = result["counts"]
        assert counts[SOURCE_BOTH] == 1
        assert counts[SOURCE_BASELINE_ONLY] == 1
        assert counts[SOURCE_CRAWLER_ONLY] == 3


# ---------------------------------------------------------------------------
# 集成测试：argparse CLI main()
# ---------------------------------------------------------------------------


class TestMainCli:
    def test_main_returns_0_on_success(
        self, runs_dir: Path, run_id: str, tmp_path: Path, capsys
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        rc = main(
            [
                "--runs-dir",
                str(runs_dir),
                "--baseline",
                str(xlsx),
                run_id,
            ]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "OK" in out
        assert run_id in out
        assert "both=" in out
        assert "audit:" in out

    def test_main_returns_1_on_no_hits(
        self, runs_dir: Path, run_id: str, tmp_path: Path, capsys
    ) -> None:
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        rc = main(
            [
                "--runs-dir",
                str(runs_dir),
                "--baseline",
                str(xlsx),
                run_id,
            ]
        )
        assert rc == 1
        err = capsys.readouterr().err
        assert "失败" in err or "暂无巡检命中" in err

    def test_main_returns_1_on_missing_baseline(
        self, runs_dir: Path, run_id: str, tmp_path: Path, capsys
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        rc = main(
            [
                "--runs-dir",
                str(runs_dir),
                "--baseline",
                str(tmp_path / "nonexistent.xlsx"),
                run_id,
            ]
        )
        assert rc == 1
        err = capsys.readouterr().err
        assert "失败" in err or "不存在" in err

    def test_main_supports_out_flag(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        rc = main(
            [
                "--runs-dir",
                str(runs_dir),
                "--baseline",
                str(xlsx),
                "--out",
                "my_diff",
                run_id,
            ]
        )
        assert rc == 0
        assert (runs_dir / run_id / "my_diff.csv").exists()

    def test_main_supports_actor_flag(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        rc = main(
            [
                "--runs-dir",
                str(runs_dir),
                "--baseline",
                str(xlsx),
                "--actor",
                "director-D999999",
                run_id,
            ]
        )
        assert rc == 0
        lines = read_audit_lines(runs_dir, run_id)
        assert lines[0]["actor"] == "director-D999999"

    def test_main_requires_baseline_arg(
        self, runs_dir: Path, run_id: str
    ) -> None:
        """--baseline 缺失 → argparse 报错（exit 2）"""
        with pytest.raises(SystemExit) as exc_info:
            main(["--runs-dir", str(runs_dir), run_id])
        assert exc_info.value.code == 2


# ---------------------------------------------------------------------------
# 端到端 subprocess 测试：python -m emr_field_ops.compare_baseline
# ---------------------------------------------------------------------------


class TestModuleEntryPoint:
    def test_python_m_invocation(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        _write_hits_jsonl(runs_dir, run_id, _four_crawler_hits())
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.compare_baseline",
                "--runs-dir",
                str(runs_dir),
                "--baseline",
                str(xlsx),
                run_id,
            ],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            timeout=30,
        )
        assert result.returncode == 0, f"stderr={result.stderr}"
        assert "OK" in result.stdout
        assert "both=" in result.stdout
        assert "audit:" in result.stdout
        # diff.csv 实际生成
        csv_path = runs_dir / run_id / f"{DEFAULT_OUT_BASENAME}.csv"
        assert csv_path.exists()
        # audit.log 多了一行
        assert count_audit_lines(runs_dir, run_id) >= 1

    def test_python_m_invocation_fails_cleanly(
        self, runs_dir: Path, run_id: str, tmp_path: Path
    ) -> None:
        """无 hits → 退出码 1 + stderr 含错误信息"""
        xlsx = _make_baseline_xlsx(_three_baseline_rows(), tmp_path / "bl.xlsx")
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.compare_baseline",
                "--runs-dir",
                str(runs_dir),
                "--baseline",
                str(xlsx),
                run_id,
            ],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            timeout=30,
        )
        assert result.returncode == 1
        assert (
            "失败" in result.stderr
            or "暂无巡检命中" in result.stderr
        )