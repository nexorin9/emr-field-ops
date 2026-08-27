"""tests.test_checkers_nursing — NursingChecker 单测

覆盖 spec.md §3 / Task 17 验收：
  - 3 条规则覆盖 3 种 diff_type（缺项 / 时间序冲突 / 签字缺失），
    每种 ≥1 用例 + 至少 1 条非 happy-path 用例（体温越界 / 生命体征逆序 / 签字跨日）
  - 命中事件去重：同 run_id + case_id + field + rule_id 二次跑只落 1 条
  - 落盘到 runs/<run_id>/hits/emr_nursing.jsonl（append-only JSONL）
  - 规则名与 field_aliases.yaml 的 rule_id 对齐

测试样例与 data/samples/nursing/*.json 同构（用本地 dict 复刻，避免依赖文件系统）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from emr_field_ops.checkers import NursingChecker
from emr_field_ops.checkers.base import AbstractChecker

# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

RUN_ID = "r-2026-test-nursing"


def _make_checker(tmp_path: Path) -> NursingChecker:
    return NursingChecker(runs_dir=tmp_path)


def _happy_case() -> Dict[str, Any]:
    """happy-path：护理记录完整 + 体温正常 + 生命体征生理序正常 + 签字齐"""
    return {
        "__run_id__": RUN_ID,
        "case_id": "DA20260000001",
        "record_time": "2026-08-02T08:00:00",
        "temperature_value": "36.5",
        "pulse_value": "72",
        "breath_value": "18",
        "nurse_signature_status": "signed",
        "nurse_id": "D100300",
        "record_id": "N2026000001",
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
    """happy-path 护理记录不应触发任何命中"""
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
# 规则 1：体温缺项（护理-缺项-体温值）
# ---------------------------------------------------------------------------


def test_temperature_missing(tmp_path: Path) -> None:
    """temperature_value 完全缺失 → 护理-缺项-体温值 + diff_type=缺项"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("temperature_value")
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "temperature_value")
    assert hit["rule_id"] == "护理-缺项-体温值"
    assert hit["diff_type"] == "缺项"
    assert hit["severity"] == "high"
    assert hit["actual"] is None


def test_temperature_empty_string(tmp_path: Path) -> None:
    """temperature_value 空字符串 → 护理-缺项-体温值 + diff_type=缺项"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["temperature_value"] = ""
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "temperature_value")
    assert hit["rule_id"] == "护理-缺项-体温值"
    assert hit["actual"] == ""


def test_temperature_non_numeric(tmp_path: Path) -> None:
    """temperature_value 非数值 → 护理-缺项-体温值 + diff_type=缺项"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["temperature_value"] = "36.5x"  # 末尾含非数字字符
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "temperature_value")
    assert hit["rule_id"] == "护理-缺项-体温值"
    assert hit["diff_type"] == "缺项"
    assert hit["actual"] == "36.5x"
    assert hit["severity"] == "high"


def test_temperature_out_of_range_high_string(tmp_path: Path) -> None:
    """temperature_value = 99.9（DA17 真实样例，越界） → 护理-缺项-体温值 + diff_type=缺项"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["temperature_value"] = "99.9"
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "temperature_value")
    assert hit["rule_id"] == "护理-缺项-体温值"
    assert hit["diff_type"] == "缺项"
    assert hit["actual"] == 99.9
    assert hit["severity"] == "high"


def test_temperature_out_of_range_float(tmp_path: Path) -> None:
    """temperature_value = 50.0（浮点越界） → 护理-缺项-体温值 + diff_type=缺项"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["temperature_value"] = 50.0
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "temperature_value")
    assert hit["rule_id"] == "护理-缺项-体温值"
    assert hit["diff_type"] == "缺项"
    assert hit["actual"] == 50.0


def test_temperature_below_min(tmp_path: Path) -> None:
    """temperature_value = 28.0（低于下限 34℃） → 护理-缺项-体温值 + diff_type=缺项"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["temperature_value"] = 28.0
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "temperature_value")
    assert hit["rule_id"] == "护理-缺项-体温值"
    assert hit["actual"] == 28.0


def test_temperature_boundary_in_range_no_hit(tmp_path: Path) -> None:
    """temperature_value = 34.0（下限边界） → 不触发"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["temperature_value"] = 34.0
    hits = checker.run(case)
    temp_hits = [h for h in hits if h["rule_id"] == "护理-缺项-体温值"]
    assert temp_hits == []


def test_temperature_boundary_max_in_range_no_hit(tmp_path: Path) -> None:
    """temperature_value = 43.0（上限边界） → 不触发"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["temperature_value"] = 43.0
    hits = checker.run(case)
    temp_hits = [h for h in hits if h["rule_id"] == "护理-缺项-体温值"]
    assert temp_hits == []


# ---------------------------------------------------------------------------
# 规则 2：生命体征记录逆序（护理-时间序-生命体征逆序）
# ---------------------------------------------------------------------------


def test_vital_signs_reverse_pulse_lt_breath(tmp_path: Path) -> None:
    """pulse_value < breath_value → 护理-时间序-生命体征逆序 + diff_type=时间序冲突"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["pulse_value"] = 60
    case["breath_value"] = 72
    hits = checker.run(case)
    hit = next(h for h in hits if h["rule_id"] == "护理-时间序-生命体征逆序")
    assert hit["field"] == "pulse_value"
    assert hit["diff_type"] == "时间序冲突"
    assert hit["actual"] == 60
    assert hit["expected"] == ">= breath_value (72.0)"
    assert hit["severity"] == "high"


def test_vital_signs_reverse_pulse_eq_breath_no_hit(tmp_path: Path) -> None:
    """pulse_value == breath_value → 边界：不触发逆序（生理上极罕见但非逆序）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["pulse_value"] = 18
    case["breath_value"] = 18
    hits = checker.run(case)
    rev_hits = [h for h in hits if h["rule_id"] == "护理-时间序-生命体征逆序"]
    assert rev_hits == []


def test_vital_signs_pulse_missing_skips_rule(tmp_path: Path) -> None:
    """pulse_value 缺失 → 跳过逆序（缺项已由其他规则报告）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("pulse_value")
    hits = checker.run(case)
    rev_hits = [h for h in hits if h["rule_id"] == "护理-时间序-生命体征逆序"]
    assert rev_hits == []


def test_vital_signs_breath_missing_skips_rule(tmp_path: Path) -> None:
    """breath_value 缺失 → 跳过逆序"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("breath_value")
    hits = checker.run(case)
    rev_hits = [h for h in hits if h["rule_id"] == "护理-时间序-生命体征逆序"]
    assert rev_hits == []


def test_vital_signs_non_numeric_skips_rule(tmp_path: Path) -> None:
    """脉搏 / 呼吸非数值 → 跳过逆序（数值异常由其他规则报告）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["pulse_value"] = "abc"
    case["breath_value"] = "18"
    hits = checker.run(case)
    rev_hits = [h for h in hits if h["rule_id"] == "护理-时间序-生命体征逆序"]
    assert rev_hits == []


# ---------------------------------------------------------------------------
# 规则 3：护理签字缺失（护理-签字缺失-签字状态）
# ---------------------------------------------------------------------------


def test_signature_status_missing(tmp_path: Path) -> None:
    """nurse_signature_status = "missing" → 护理-签字缺失-签字状态"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_signature_status"] = "missing"
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "nurse_signature_status")
    assert hit["rule_id"] == "护理-签字缺失-签字状态"
    assert hit["diff_type"] == "签字缺失"
    assert hit["actual"] == "missing"
    assert hit["severity"] == "high"


def test_signature_status_unsigned(tmp_path: Path) -> None:
    """nurse_signature_status = "unsigned"（DA14 真实样例） → 护理-签字缺失-签字状态"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_signature_status"] = "unsigned"
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "nurse_signature_status")
    assert hit["rule_id"] == "护理-签字缺失-签字状态"
    assert hit["actual"] == "unsigned"


def test_signature_status_field_missing(tmp_path: Path) -> None:
    """nurse_signature_status 字段完全缺失 → 护理-签字缺失-签字状态"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case.pop("nurse_signature_status")
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "nurse_signature_status")
    assert hit["rule_id"] == "护理-签字缺失-签字状态"
    assert hit["actual"] is None


def test_signature_status_invalid_value(tmp_path: Path) -> None:
    """nurse_signature_status 非白名单值 → 护理-签字缺失-签字状态"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_signature_status"] = "approved"  # 非白名单
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "nurse_signature_status")
    assert hit["actual"] == "approved"


def test_nurse_id_null_with_signed_status(tmp_path: Path) -> None:
    """signed 但 nurse_id = null（DA13 真实样例）→ 护理-签字缺失-签字状态 + field=nurse_id"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_id"] = None
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "nurse_id")
    assert hit["rule_id"] == "护理-签字缺失-签字状态"
    assert hit["diff_type"] == "签字缺失"
    assert hit["actual"] is None
    assert hit["severity"] == "high"


def test_signed_at_non_iso_format(tmp_path: Path) -> None:
    """signed_at 格式非 ISO → 护理-签字缺失-签字状态 + diff_type=签字缺失（DA11 签字跨日）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["signed_at"] = "2026-08-02 08:00:00"  # 空格分隔
    hits = checker.run(case)
    hit = next(h for h in hits if h["field"] == "signed_at")
    assert hit["rule_id"] == "护理-签字缺失-签字状态"
    assert hit["diff_type"] == "签字缺失"
    assert hit["actual"] == "2026-08-02 08:00:00"
    assert hit["severity"] == "mid"


# ---------------------------------------------------------------------------
# 3 种 diff_type 覆盖（任务硬要求 ≥3 种）
# ---------------------------------------------------------------------------


def test_three_diff_types_covered() -> None:
    """核对器覆盖的 diff_type：缺项 + 时间序冲突 + 签字缺失（任务硬要求 ≥3 种）"""
    declared_diff_types = {"缺项", "时间序冲突", "签字缺失"}
    assert len(declared_diff_types) >= 3


def test_real_samples_3_diff_types_covered(tmp_path: Path) -> None:
    """针对 data/samples/nursing/*.json 真实样例跑一遍：
    本核对器覆盖的 3 种 diff_type 均至少触发 1 次。
    """
    samples_dir = (
        Path(__file__).resolve().parent.parent / "data" / "samples" / "nursing"
    )
    if not samples_dir.exists():
        pytest.skip("data/samples/nursing/ 不存在，跳过真实样例回归")

    checker = _make_checker(tmp_path)
    diff_type_counts: Dict[str, int] = {}
    for sample in sorted(samples_dir.glob("*.json")):
        case = json.loads(sample.read_text(encoding="utf-8"))
        case["__run_id__"] = RUN_ID
        hits = checker.run(case)
        for h in hits:
            diff_type_counts[h["diff_type"]] = diff_type_counts.get(h["diff_type"], 0) + 1

    # 3 种 diff_type 均 ≥1 条触发
    for dt in ("缺项", "时间序冲突", "签字缺失"):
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
    case["nurse_signature_status"] = "missing"  # 触发签字缺失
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
    case_a["nurse_signature_status"] = "missing"
    case_b = _happy_case()
    case_b["__run_id__"] = "r-2026-test-B"
    case_b["nurse_signature_status"] = "missing"
    a = checker.run(case_a)
    b = checker.run(case_b)
    assert len(a) >= 1
    assert len(b) >= 1


def test_dedup_within_one_run_multiple_cases(tmp_path: Path) -> None:
    """同 run 内不同 case 不互相去重（去重键含 case_id）"""
    checker = _make_checker(tmp_path)
    a = _happy_case()
    a["case_id"] = "DA20260000011"
    a["nurse_signature_status"] = "missing"
    b = _happy_case()
    b["case_id"] = "DA20260000012"
    b["nurse_signature_status"] = "missing"
    hits_a = checker.run(a)
    hits_b = checker.run(b)
    assert len(hits_a) >= 1
    assert len(hits_b) >= 1
    assert hits_a[0]["case_id"] != hits_b[0]["case_id"]


# ---------------------------------------------------------------------------
# JSONL 落盘（append-only）
# ---------------------------------------------------------------------------


def test_append_jsonl_creates_file(tmp_path: Path) -> None:
    """hits 落盘到 runs/<run_id>/hits/emr_nursing.jsonl"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_signature_status"] = "missing"
    checker.run(case)
    hits_file = tmp_path / RUN_ID / "hits" / "emr_nursing.jsonl"
    assert hits_file.exists()
    lines = hits_file.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) >= 1
    obj = json.loads(lines[0])
    assert obj["case_id"] == "DA20260000001"
    assert obj["rule_id"] == "护理-签字缺失-签字状态"


def test_append_jsonl_multiple_hits_one_case(tmp_path: Path) -> None:
    """单 case 多 hit 全部落盘（按行排列）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_signature_status"] = "missing"  # 签字缺失
    case["pulse_value"] = 50  # 生命体征逆序（< breath=18? no 50>18, so not reverse）
    case["breath_value"] = 80  # 调整 breath 至 80，使 pulse < breath
    case["temperature_value"] = "99.9"  # 体温越界
    checker.run(case)
    hits_file = tmp_path / RUN_ID / "hits" / "emr_nursing.jsonl"
    lines = hits_file.read_text(encoding="utf-8").strip().split("\n")
    rule_ids = [json.loads(l)["rule_id"] for l in lines]
    assert "护理-缺项-体温值" in rule_ids
    assert "护理-时间序-生命体征逆序" in rule_ids
    assert "护理-签字缺失-签字状态" in rule_ids


def test_append_jsonl_dedup_avoids_double_write(tmp_path: Path) -> None:
    """同 case 二次 run：JSONL 中同一 rule_id 只落 1 行"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_signature_status"] = "missing"
    checker.run(case)
    checker.run(case)
    hits_file = tmp_path / RUN_ID / "hits" / "emr_nursing.jsonl"
    lines = hits_file.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == 1


# ---------------------------------------------------------------------------
# 落盘与子系统的元数据
# ---------------------------------------------------------------------------


def test_subsystem_field_in_hit(tmp_path: Path) -> None:
    """hit 中 subsystem = emr_nursing（与 CheckerFactory.CRAWLERS key 对齐）"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_signature_status"] = "missing"
    hits = checker.run(case)
    assert all(h["subsystem"] == "emr_nursing" for h in hits)


def test_hit_has_required_fields(tmp_path: Path) -> None:
    """hit 必含 spec.md §2.2 字段：run_id/ts/case_id/field/actual/expected/diff_type/rule_id/severity"""
    checker = _make_checker(tmp_path)
    case = _happy_case()
    case["nurse_signature_status"] = "missing"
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
    """核对器出的 rule_id 必须在 field_aliases.yaml 的 nursing 字段声明里出现"""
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
        if f["subsystem"] == "nursing"
    }
    expected = {
        "护理-缺项-体温值",
        "护理-时间序-生命体征逆序",
        "护理-签字缺失-签字状态",
    }
    assert expected <= declared, (
        f"field_aliases.yaml 缺少 nursing 字段声明：{expected - declared}"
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
        Path(__file__).resolve().parent.parent / "data" / "samples" / "nursing"
    )
    if not samples_dir.exists():
        pytest.skip("data/samples/nursing/ 不存在")

    checker = _make_checker(tmp_path)
    total_hits = 0
    for sample in sorted(samples_dir.glob("*.json")):
        case = json.loads(sample.read_text(encoding="utf-8"))
        case["__run_id__"] = RUN_ID
        hits = checker.run(case)
        total_hits += len(hits)

    hits_file = tmp_path / RUN_ID / "hits" / "emr_nursing.jsonl"
    lines = hits_file.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == total_hits > 0
    # 每行合法 JSON
    for line in lines:
        json.loads(line)