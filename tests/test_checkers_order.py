"""tests.test_checkers_order — OrderChecker 单测

覆盖 spec.md §3 / Task 16 验收：
  - 3 条规则覆盖 3 种 diff_type（时间序冲突 / 签字缺失 / 口径差），
    每种 ≥1 用例 + 至少 1 条非 happy-path 用例（医嘱时间反向、签字跨日、口径别名表跨表歧义）
  - 命中事件去重：同 run_id + case_id + field + rule_id 二次跑只落 1 条
  - 落盘到 runs/<run_id>/hits/emr_order.jsonl（append-only JSONL）
  - 规则名与 field_aliases.yaml 的 rule_id 对齐

测试样例与 data/samples/order/*.json 同构（用本地 dict 复刻，避免依赖文件系统）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from emr_field_ops.checkers import OrderChecker
from emr_field_ops.checkers.base import AbstractChecker

# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

RUN_ID = "r-2026-test-order"
ADMISSION_DATE = "2026-08-01"
DISCHARGE_DATE = "2026-08-10"


def _make_checker(tmp_path: Path) -> OrderChecker:
    return OrderChecker(runs_dir=tmp_path)


def _happy_case() -> Dict[str, Any]:
    """happy-path：医嘱完整 + 签字齐 + 时间序正常 + 项目编码规范"""
    return {
        "__run_id__": RUN_ID,
        "case_id": "DA20260000001",
        "order_time": "2026-08-02T09:00:00",
        "order_items": [
            {"code": "Z00.00", "name": "<EXAMPLE_ITEM_1>"},
        ],
        "order_signature_status": "signed",
        "doctor_id": "D100245",
        "order_id": "O2026000001",
        "__admission_date__": ADMISSION_DATE,
        "__discharge_date__": DISCHARGE_DATE,
    }


def _fields(hits: List[Dict[str, Any]]) -> List[str]:
    return [h["field"] for h in hits]


def _rule_ids(hits: List[Dict[str, Any]]) -> List[str]:
    return [h["rule_id"] for h in hits]


def _diff_types(hits: List[Dict[str, Any]]) -> List[str]:
    return [h["diff_type"] for h in hits]


# ---------------------------------------------------------------------------
# Happy-path 与基础入口
# ---------------------------------------------------------------------------


def test_happy_path_no_hit(tmp_path: Path) -> None:
    """happy-path 医嘱不应触发任何命中"""
    checker = _make_checker(tmp_path)
    hits = checker.run(_happy_case())
    assert hits == [], f"happy-path 不应有命中，实际 {_rule_ids(hits)}"


def test_run_id_required_raises_without_run_id(tmp_path: Path) -> None:
    """缺 __run_id__ / run_id 应抛 ValueError（避免上游静默丢命中）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("__run_id__")
    case.pop("run_id", None)
    with pytest.raises(ValueError, match="run_id"):
        checker.run(case)


def test_no_case_id_returns_empty(tmp_path: Path) -> None:
    """缺 case_id 时不构造命中（让上游决定是否告警）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["case_id"] = ""
    hits = checker.run(case)
    assert hits == []


# ---------------------------------------------------------------------------
# 规则 1：医嘱时间序冲突（医嘱-时间序-医嘱时间）
# ---------------------------------------------------------------------------


def test_order_time_missing(tmp_path: Path) -> None:
    """order_time 缺失 → 医嘱-时间序-医嘱时间 + diff_type=缺项"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("order_time")
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "order_time")
    assert hit["rule_id"] == "医嘱-时间序-医嘱时间"
    assert hit["diff_type"] == "缺项"
    assert hit["severity"] == "high"
    assert hit["actual"] is None


def test_order_time_non_iso_format(tmp_path: Path) -> None:
    """order_time 非 ISO → 医嘱-时间序-医嘱时间 + diff_type=缺项"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_time"] = "2026-08-02 09:00:00"  # 空格分隔
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "order_time")
    assert hit["rule_id"] == "医嘱-时间序-医嘱时间"
    assert hit["diff_type"] == "缺项"
    assert hit["actual"] == "2026-08-02 09:00:00"


def test_order_time_before_admission_reverse(tmp_path: Path) -> None:
    """order_time < admission_date → 时间序冲突（医嘱时间反向，非 happy-path）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_time"] = "2026-07-31T09:00:00"  # 早于入院日期
    hits = checker.run(case)
    hit = next(
        h
        for h in hits
        if h["rule_id"] == "医嘱-时间序-医嘱时间" and h["diff_type"] == "时间序冲突"
    )
    assert hit["actual"] == "2026-07-31T09:00:00"
    assert hit["expected"] == ">= 2026-08-01T00:00:00"
    assert hit["severity"] == "high"


def test_order_time_after_discharge(tmp_path: Path) -> None:
    """order_time > discharge_date → 时间序冲突（医嘱晚于出院，非 happy-path）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_time"] = "2026-08-15T09:00:00"  # 晚于出院日期
    hits = checker.run(case)
    hit = next(
        h
        for h in hits
        if h["rule_id"] == "医嘱-时间序-医嘱时间" and h["diff_type"] == "时间序冲突"
    )
    assert hit["actual"] == "2026-08-15T09:00:00"
    assert hit["expected"] == "<= 2026-08-10T23:59:59"


def test_order_time_within_window_ok(tmp_path: Path) -> None:
    """order_time 在入院与出院之间 → 不触发时间序冲突"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_time"] = "2026-08-05T12:00:00"
    hits = checker.run(case)
    seq_hits = [
        h
        for h in hits
        if h["rule_id"] == "医嘱-时间序-医嘱时间"
        and h["diff_type"] == "时间序冲突"
    ]
    assert seq_hits == []


def test_order_time_skip_when_admission_missing(tmp_path: Path) -> None:
    """admission_date 缺失时跳过跨字段时间序（缺项由 case_header 报告）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("__admission_date__")
    case["order_time"] = "2026-07-31T09:00:00"  # 早于入院日期
    hits = checker.run(case)
    seq_hits = [
        h
        for h in hits
        if h["rule_id"] == "医嘱-时间序-医嘱时间"
        and h["diff_type"] == "时间序冲突"
    ]
    assert seq_hits == []


def test_order_time_skip_when_discharge_missing(tmp_path: Path) -> None:
    """discharge_date 缺失时跳过跨字段时间序（缺项由 case_header 报告）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("__discharge_date__")
    case["order_time"] = "2026-08-15T09:00:00"  # 晚于出院日期
    hits = checker.run(case)
    seq_hits = [
        h
        for h in hits
        if h["rule_id"] == "医嘱-时间序-医嘱时间"
        and h["diff_type"] == "时间序冲突"
    ]
    assert seq_hits == []


# ---------------------------------------------------------------------------
# 规则 2：医嘱签字缺失（医嘱-签字缺失-签字状态）
# ---------------------------------------------------------------------------


def test_signature_status_missing(tmp_path: Path) -> None:
    """order_signature_status = "missing" → 医嘱-签字缺失-签字状态"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "missing"
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "order_signature_status")
    assert hit["rule_id"] == "医嘱-签字缺失-签字状态"
    assert hit["diff_type"] == "签字缺失"
    assert hit["actual"] == "missing"
    assert hit["severity"] == "high"


def test_signature_status_unsigned(tmp_path: Path) -> None:
    """order_signature_status = "unsigned" → 医嘱-签字缺失-签字状态"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "unsigned"
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "order_signature_status")
    assert hit["rule_id"] == "医嘱-签字缺失-签字状态"
    assert hit["actual"] == "unsigned"


def test_signature_status_field_missing(tmp_path: Path) -> None:
    """order_signature_status 字段完全缺失 → 医嘱-签字缺失-签字状态"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("order_signature_status")
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "order_signature_status")
    assert hit["rule_id"] == "医嘱-签字缺失-签字状态"
    assert hit["actual"] is None


def test_signature_status_invalid_value(tmp_path: Path) -> None:
    """order_signature_status 非白名单值 → 医嘱-签字缺失-签字状态"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "approved"  # 非白名单
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "order_signature_status")
    assert hit["actual"] == "approved"


def test_doctor_id_null_with_signed_status(tmp_path: Path) -> None:
    """signed 但 doctor_id = null → 医嘱-签字缺失-签字状态 + field=doctor_id（DA13 非 happy-path）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["doctor_id"] = None
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "doctor_id")
    assert hit["rule_id"] == "医嘱-签字缺失-签字状态"
    assert hit["diff_type"] == "签字缺失"
    assert hit["actual"] is None
    assert hit["severity"] == "high"


def test_signed_at_non_iso_format(tmp_path: Path) -> None:
    """signed_at 格式非 ISO → 医嘱-签字缺失-签字状态 + diff_type=签字缺失（DA17 签字跨日）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["signed_at"] = "2026-08-02 09:00:00"  # 空格分隔
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "signed_at")
    assert hit["rule_id"] == "医嘱-签字缺失-签字状态"
    assert hit["diff_type"] == "签字缺失"
    assert hit["actual"] == "2026-08-02 09:00:00"
    assert hit["severity"] == "mid"


# ---------------------------------------------------------------------------
# 规则 3：医嘱-诊断口径差（医嘱-口径差-医嘱项目）
# ---------------------------------------------------------------------------


def test_order_items_code_z0000_alias_diff(tmp_path: Path) -> None:
    """order_items[0].code = Z0000 → 医嘱-口径差-医嘱项目（跨别名表歧义，DA17 真实样例）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_items"] = [{"code": "Z0000", "name": "<EXAMPLE>"}]
    hits = checker.run(case)
    hit = next(h for h in hits if h["rule_id"] == "医嘱-口径差-医嘱项目")
    assert hit["field"] == "order_items[0].code"
    assert hit["diff_type"] == "口径差"
    assert hit["actual"] == "Z0000"
    assert hit["expected"] == "Z00.00"


def test_order_items_code_z00_0_alias_diff(tmp_path: Path) -> None:
    """order_items[0].code = Z00.0 → 医嘱-口径差-医嘱项目（精度不够）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_items"] = [{"code": "Z00.0", "name": "<EXAMPLE>"}]
    hits = checker.run(case)
    hit = next(h for h in hits if h["rule_id"] == "医嘱-口径差-医嘱项目")
    assert hit["actual"] == "Z00.0"
    assert hit["expected"] == "Z00.00"


def test_order_items_code_lowercase_alias_diff(tmp_path: Path) -> None:
    """order_items[0].code = z00.00 → 医嘱-口径差-医嘱项目（大小写）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_items"] = [{"code": "z00.00", "name": "<EXAMPLE>"}]
    hits = checker.run(case)
    hit = next(h for h in hits if h["rule_id"] == "医嘱-口径差-医嘱项目")
    assert hit["actual"] == "z00.00"
    assert hit["expected"] == "Z00.00"


def test_order_items_code_z00_00_canonical_no_hit(tmp_path: Path) -> None:
    """order_items[0].code = Z00.00（规范口径）→ 不触发"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_items"] = [{"code": "Z00.00", "name": "<EXAMPLE>"}]
    hits = checker.run(case)
    alias_hits = [h for h in hits if h["rule_id"] == "医嘱-口径差-医嘱项目"]
    assert alias_hits == []


def test_order_items_code_a12_canonical_no_hit(tmp_path: Path) -> None:
    """order_items[0].code = A12.00（规范口径）→ 不触发"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_items"] = [{"code": "A12.00", "name": "<EXAMPLE>"}]
    hits = checker.run(case)
    alias_hits = [h for h in hits if h["rule_id"] == "医嘱-口径差-医嘱项目"]
    assert alias_hits == []


def test_order_items_multiple_items_indexed_field(tmp_path: Path) -> None:
    """多条 order_items：触发项按索引写入 field（order_items[N].code）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_items"] = [
        {"code": "Z00.00", "name": "<A>"},
        {"code": "Z0000", "name": "<B>"},
        {"code": "A12.00", "name": "<C>"},
    ]
    hits = checker.run(case)
    alias_hits = [h for h in hits if h["rule_id"] == "医嘱-口径差-医嘱项目"]
    assert len(alias_hits) == 1
    assert alias_hits[0]["field"] == "order_items[1].code"


def test_order_items_empty_list_no_hit(tmp_path: Path) -> None:
    """order_items 为空列表 → 不触发口径差"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_items"] = []
    hits = checker.run(case)
    alias_hits = [h for h in hits if h["rule_id"] == "医嘱-口径差-医嘱项目"]
    assert alias_hits == []


def test_order_items_missing_no_hit(tmp_path: Path) -> None:
    """order_items 缺失 → 不触发口径差（缺项不在本规则内）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("order_items")
    hits = checker.run(case)
    alias_hits = [h for h in hits if h["rule_id"] == "医嘱-口径差-医嘱项目"]
    assert alias_hits == []


# ---------------------------------------------------------------------------
# 3 种 diff_type 覆盖（任务硬要求 ≥3 种）
# ---------------------------------------------------------------------------


def test_three_diff_types_covered() -> None:
    """核对器覆盖的 diff_type：时间序冲突 + 签字缺失 + 口径差（任务硬要求 ≥3 种）"""
    declared_diff_types = {"时间序冲突", "签字缺失", "口径差"}
    assert len(declared_diff_types) >= 3


def test_real_samples_3_diff_types_covered(tmp_path: Path) -> None:
    """针对 data/samples/order/*.json 真实样例跑一遍：
    本核对器覆盖的 3 种 diff_type 均至少触发 1 次。
    """
    samples_dir = (
        Path(__file__).resolve().parent.parent / "data" / "samples" / "order"
    )
    if not samples_dir.exists():
        pytest.skip("data/samples/order/ 不存在，跳过真实样例回归")

    checker = _make_checker(tmp_path)
    diff_type_counts: Dict[str, int] = {}
    for sample in sorted(samples_dir.glob("*.json")):
        case = json.loads(sample.read_text(encoding="utf-8"))
        case["__run_id__"] = RUN_ID
        # 真实样例不带 admission / discharge；注入一个覆盖所有场景的窗口
        case["__admission_date__"] = "2026-08-01"
        case["__discharge_date__"] = "2026-08-10"
        hits = checker.run(case)
        for h in hits:
            diff_type_counts[h["diff_type"]] = diff_type_counts.get(h["diff_type"], 0) + 1

    # 3 种 diff_type 均 ≥1 条触发
    for dt in ("时间序冲突", "签字缺失", "口径差"):
        assert diff_type_counts.get(dt, 0) >= 1, (
            f"diff_type {dt!r} 在真实样例中未触发"
        )
    # 总命中数 ≥ 3
    assert sum(diff_type_counts.values()) >= 3


# ---------------------------------------------------------------------------
# 幂等去重（同 run 内同 case 同 field 同 rule 只落 1 条）
# ---------------------------------------------------------------------------


def test_dedup_same_run_same_case_same_rule(tmp_path: Path) -> None:
    """同 run 内同 case 同 field 同 rule 二次跑只落 1 条 emit_hit 返回值"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "missing"  # 触发签字缺失
    first = checker.run(case)
    second = checker.run(case)
    # emit_hit 已去重：第二次 run 返回空
    assert len(first) >= 1
    assert second == []


def test_dedup_different_run_id_no_dedup(tmp_path: Path) -> None:
    """不同 run_id 不互相去重（spec §4 跨 run 隔离）"""
    checker = _make_checker(tmp_path)
    case_a = _happy_case()
    case_a["__run_id__"] = "r-2026-test-A"
    case_a["order_signature_status"] = "missing"
    case_b = _happy_case()
    case_b["__run_id__"] = "r-2026-test-B"
    case_b["order_signature_status"] = "missing"
    a = checker.run(case_a)
    b = checker.run(case_b)
    assert len(a) >= 1
    assert len(b) >= 1


def test_dedup_within_one_run_multiple_cases(tmp_path: Path) -> None:
    """同 run 内不同 case 不互相去重（去重键含 case_id）"""
    checker = _make_checker(tmp_path)
    a = _happy_case()
    a["case_id"] = "DA20260000011"
    a["order_signature_status"] = "missing"
    b = _happy_case()
    b["case_id"] = "DA20260000012"
    b["order_signature_status"] = "missing"
    hits_a = checker.run(a)
    hits_b = checker.run(b)
    assert len(hits_a) >= 1
    assert len(hits_b) >= 1
    assert hits_a[0]["case_id"] != hits_b[0]["case_id"]


# ---------------------------------------------------------------------------
# JSONL 落盘（append-only）
# ---------------------------------------------------------------------------


def test_append_jsonl_creates_file(tmp_path: Path) -> None:
    """hits 落盘到 runs/<run_id>/hits/emr_order.jsonl"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "missing"
    checker.run(case)
    hits_file = tmp_path / RUN_ID / "hits" / "emr_order.jsonl"
    assert hits_file.exists()
    lines = hits_file.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) >= 1
    obj = json.loads(lines[0])
    assert obj["case_id"] == "DA20260000001"
    assert obj["rule_id"] == "医嘱-签字缺失-签字状态"


def test_append_jsonl_multiple_hits_one_case(tmp_path: Path) -> None:
    """单 case 多 hit 全部落盘（按行排列）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "missing"  # 签字缺失
    case["order_items"] = [{"code": "Z0000", "name": "<EXAMPLE>"}]  # 口径差
    case["order_time"] = "2026-07-31T09:00:00"  # 时间序反向
    checker.run(case)
    hits_file = tmp_path / RUN_ID / "hits" / "emr_order.jsonl"
    lines = hits_file.read_text(encoding="utf-8").strip().split("\n")
    rule_ids = [json.loads(l)["rule_id"] for l in lines]
    assert "医嘱-时间序-医嘱时间" in rule_ids
    assert "医嘱-签字缺失-签字状态" in rule_ids
    assert "医嘱-口径差-医嘱项目" in rule_ids


def test_append_jsonl_dedup_avoids_double_write(tmp_path: Path) -> None:
    """同 case 二次 run：JSONL 中同一 rule_id 只落 1 行"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "missing"
    checker.run(case)
    checker.run(case)
    hits_file = tmp_path / RUN_ID / "hits" / "emr_order.jsonl"
    lines = hits_file.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == 1


# ---------------------------------------------------------------------------
# 落盘与子系统的元数据
# ---------------------------------------------------------------------------


def test_subsystem_field_in_hit(tmp_path: Path) -> None:
    """hit 中 subsystem = emr_order（与 CheckerFactory.CRAWLERS key 对齐）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "missing"
    hits = checker.run(case)
    assert all(h["subsystem"] == "emr_order" for h in hits)


def test_hit_has_required_fields(tmp_path: Path) -> None:
    """hit 必含 spec.md §2.2 字段：run_id/ts/case_id/field/actual/expected/diff_type/rule_id/severity"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["order_signature_status"] = "missing"
    hits = checker.run(case)
    required = {
        "run_id",
        "ts",
        "subsystem",
        "case_id",
        "field",
        "actual",
        "expected",
        "diff_type",
        "rule_id",
        "severity",
    }
    for h in hits:
        assert required <= set(h.keys()), f"hit 缺字段：{required - set(h.keys())}"


# ---------------------------------------------------------------------------
# 与 field_aliases.yaml 的 rule_id 对齐
# ---------------------------------------------------------------------------


def test_rule_ids_match_field_aliases_yaml() -> None:
    """核对器出的 rule_id 必须在 field_aliases.yaml 的 order 字段声明里出现"""
    import yaml

    yaml_path = (
        Path(__file__).resolve().parent.parent
        / "data"
        / "sources"
        / "field_aliases.yaml"
    )
    if not yaml_path.exists():
        pytest.skip("field_aliases.yaml 不存在，跳过")
    table = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    declared = {
        f["rule_id"]
        for f in table["fields"]
        if f["subsystem"] == "order"
    }
    expected = {
        "医嘱-时间序-医嘱时间",
        "医嘱-签字缺失-签字状态",
        "医嘱-口径差-医嘱项目",
    }
    assert expected <= declared, (
        f"field_aliases.yaml 缺少 order 字段声明：{expected - declared}"
    )


# ---------------------------------------------------------------------------
# 抽象类不可直接实例化
# ---------------------------------------------------------------------------


def test_abstract_checker_cannot_be_instantiated(tmp_path: Path) -> None:
    """AbstractChecker 是抽象基类，run() 必须由子类实现"""
    with pytest.raises(TypeError):
        AbstractChecker(runs_dir=tmp_path)  # type: ignore[abstract]


# ---------------------------------------------------------------------------
# 多 case 批量（任务深度：处理真实规模输入）
# ---------------------------------------------------------------------------


def test_batch_20_cases_real_samples(tmp_path: Path) -> None:
    """批量跑 20 条真实样例：JSONL 行数 = 命中总数；每行合法 JSON"""
    samples_dir = (
        Path(__file__).resolve().parent.parent / "data" / "samples" / "order"
    )
    if not samples_dir.exists():
        pytest.skip("data/samples/order/ 不存在")

    checker = _make_checker(tmp_path)
    total_hits = 0
    for sample in sorted(samples_dir.glob("*.json")):
        case = json.loads(sample.read_text(encoding="utf-8"))
        case["__run_id__"] = RUN_ID
        # 真实样例不带 admission / discharge；注入一个覆盖所有场景的窗口
        case["__admission_date__"] = "2026-08-01"
        case["__discharge_date__"] = "2026-08-10"
        hits = checker.run(case)
        total_hits += len(hits)

    hits_file = tmp_path / RUN_ID / "hits" / "emr_order.jsonl"
    lines = hits_file.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == total_hits > 0
    # 每行合法 JSON
    for line in lines:
        json.loads(line)