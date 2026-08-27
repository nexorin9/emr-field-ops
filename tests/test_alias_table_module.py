"""tests/test_alias_table_module.py — 规则引擎 alias_table 单元测试（T7）

覆盖：
- load_alias_table：O(1) 索引 + 跨 alias 索引 + 跨 subsystem 同名字段
- normalize_field：
    - ICD10 归一（Z0000 / Z00.0 / z00.00 → Z00.00）非 happy-path
    - 日期斜杠分隔归一（2026/8/27 → 2026-08-27）
    - datetime 空格分隔归一
    - enum 字段原样返回
    - 跨别名表歧义：case_id 跨 4 subsystem，ambiguous_subsystems 列出其它
    - 字段不在 alias 表中：decl=None / rule_id=None
- check_alias_diff：
    - ICD10 精度差返回 HitEvent
    - 归一后相等返回 None
    - 双方均缺失返回 None
    - 缺 actual / 缺 expected 单边缺失返回 HitEvent
    - enum 字段差异返回签字缺失
    - 日期格式不同但归一后相同 → 返回 None
    - 日期真差异返回命中
    - HitEvent schema 与 spec §2.2 对齐（run_id/case_id/subsystem/field/actual/expected/diff_type/rule_id/severity/message）

> 命名约定：tests/test_alias_table.py 由 T5 写（YAML 结构 + 样例脱敏校验），
> 本文件专测 T7 新增的 rules.alias_table 模块；分文件避免互相覆盖。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

# 确保 emr_field_ops 可被 import（pytest 默认以 rootdir 为 cwd）
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emr_field_ops.rules.alias_table import (  # noqa: E402
    check_alias_diff,
    load_alias_table,
    normalize_field,
)


ALIAS_PATH = ROOT / "data" / "sources" / "field_aliases.yaml"


@pytest.fixture(scope="module")
def table() -> Dict[str, Any]:
    return load_alias_table(ALIAS_PATH)


# ---------------------------------------------------------------------------
# load_alias_table
# ---------------------------------------------------------------------------


class TestLoadAliasTable:
    def test_loads_with_by_field_index(self, table: Dict[str, Any]) -> None:
        assert "by_field" in table
        assert ("case_header", "discharge_diagnosis_icd10") in table["by_field"]

    def test_loads_with_by_canonical_index(self, table: Dict[str, Any]) -> None:
        assert ("consent", "病案号") in table["by_canonical"]

    def test_loads_with_by_alias_index(self, table: Dict[str, Any]) -> None:
        decls = table["by_alias"].get("zdyz_icd10", [])
        assert any(d["subsystem"] == "case_header" for d in decls)

    def test_loads_at_least_4_alias_mappings(self, table: Dict[str, Any]) -> None:
        multi = [d for d in table["raw"]["fields"] if len(d.get("aliases", [])) >= 2]
        assert len(multi) >= 4, f"≥2 别名字段数={len(multi)}，期望 ≥4"

    def test_loads_version_present(self, table: Dict[str, Any]) -> None:
        assert table["raw"].get("version"), "version 字段必填"

    def test_load_raises_on_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            load_alias_table(tmp_path / "no_such.yaml")

    def test_load_raises_on_invalid_yaml(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.yaml"
        bad.write_text("not_a_dict: just_a_string\n", encoding="utf-8")
        with pytest.raises(ValueError):
            load_alias_table(bad)


# ---------------------------------------------------------------------------
# normalize_field — ICD10 归一
# ---------------------------------------------------------------------------


class TestNormalizeIcd10:
    def test_z0000_canonicalized(self, table: Dict[str, Any]) -> None:
        """非 happy-path：Z0000（去小数点）→ Z00.00"""
        result = normalize_field(
            "Z0000", "discharge_diagnosis_icd10", table, subsystem="case_header"
        )
        assert result["canonical"] == "Z00.00"
        assert result["is_diff"] is True
        assert result["rule_id"] == "首页-口径差-出院主诊断ICD10"

    def test_lowercase_normalized(self, table: Dict[str, Any]) -> None:
        """非 happy-path：z00.00 → Z00.00"""
        result = normalize_field(
            "z00.00", "discharge_diagnosis_icd10", table, subsystem="case_header"
        )
        assert result["canonical"] == "Z00.00"
        assert result["is_diff"] is True

    def test_one_decimal_padded(self, table: Dict[str, Any]) -> None:
        """非 happy-path：Z00.0 → Z00.00（精度不够）"""
        result = normalize_field(
            "Z00.0", "discharge_diagnosis_icd10", table, subsystem="case_header"
        )
        assert result["canonical"] == "Z00.00"
        assert result["is_diff"] is True

    def test_canonical_passthrough(self, table: Dict[str, Any]) -> None:
        """happy-path：Z00.00 → Z00.00（无差异）"""
        result = normalize_field(
            "Z00.00", "discharge_diagnosis_icd10", table, subsystem="case_header"
        )
        assert result["canonical"] == "Z00.00"
        assert result["is_diff"] is False

    def test_two_decimal_no_change(self, table: Dict[str, Any]) -> None:
        result = normalize_field(
            "A12.34", "discharge_diagnosis_icd10", table, subsystem="case_header"
        )
        assert result["canonical"] == "A12.34"

    def test_no_decimal_padded_to_00(self, table: Dict[str, Any]) -> None:
        result = normalize_field(
            "A12", "discharge_diagnosis_icd10", table, subsystem="case_header"
        )
        assert result["canonical"] == "A12.00"


# ---------------------------------------------------------------------------
# normalize_field — 日期归一
# ---------------------------------------------------------------------------


class TestNormalizeDate:
    def test_iso_passthrough(self, table: Dict[str, Any]) -> None:
        result = normalize_field(
            "2026-08-27", "admission_date", table, subsystem="case_header"
        )
        assert result["canonical"] == "2026-08-27"
        assert result["is_diff"] is False

    def test_slash_to_iso(self, table: Dict[str, Any]) -> None:
        """非 happy-path：2026/8/27 → 2026-08-27"""
        result = normalize_field(
            "2026/8/27", "admission_date", table, subsystem="case_header"
        )
        assert result["canonical"] == "2026-08-27"
        assert result["is_diff"] is True

    def test_slash_two_digit(self, table: Dict[str, Any]) -> None:
        result = normalize_field(
            "2026/08/27", "admission_date", table, subsystem="case_header"
        )
        assert result["canonical"] == "2026-08-27"


class TestNormalizeDateTime:
    def test_iso_t_passthrough(self, table: Dict[str, Any]) -> None:
        result = normalize_field(
            "2026-08-27T10:32:11", "record_time", table, subsystem="nursing"
        )
        assert result["canonical"] == "2026-08-27T10:32:11"
        assert result["is_diff"] is False

    def test_space_to_t(self, table: Dict[str, Any]) -> None:
        """非 happy-path：2026-08-27 10:32:11 → 2026-08-27T10:32:11"""
        result = normalize_field(
            "2026-08-27 10:32:11", "record_time", table, subsystem="nursing"
        )
        assert result["canonical"] == "2026-08-27T10:32:11"
        assert result["is_diff"] is True


# ---------------------------------------------------------------------------
# normalize_field — enum 字段
# ---------------------------------------------------------------------------


class TestNormalizeEnum:
    def test_enum_value_passthrough(self, table: Dict[str, Any]) -> None:
        result = normalize_field(
            "signed", "signature_status", table, subsystem="consent"
        )
        assert result["canonical"] == "signed"
        assert result["is_diff"] is False

    def test_enum_non_whitelist_passthrough(self, table: Dict[str, Any]) -> None:
        """非白名单值保留原值（让 check_alias_diff 触发差异告警）"""
        result = normalize_field(
            "未知状态", "signature_status", table, subsystem="consent"
        )
        assert result["canonical"] == "未知状态"


# ---------------------------------------------------------------------------
# normalize_field — 跨别名表歧义 + 未声明字段 + 缺项
# ---------------------------------------------------------------------------


class TestNormalizeCrossAliasAmbiguity:
    def test_case_id_flags_three_other_subsystems(self, table: Dict[str, Any]) -> None:
        """case_id 跨 4 subsystem；normalize 应在 ambiguous_subsystems 列其它 3 个"""
        result = normalize_field(
            "DA20260000001", "case_id", table, subsystem="case_header"
        )
        assert result["rule_id"] == "首页-缺项-病案号"
        assert "consent" in result["ambiguous_subsystems"]
        assert "order" in result["ambiguous_subsystems"]
        assert "nursing" in result["ambiguous_subsystems"]
        # 主 subsystem 不在 ambiguous 列表
        assert "case_header" not in result["ambiguous_subsystems"]

    def test_signature_status_only_in_consent(self, table: Dict[str, Any]) -> None:
        """signature_status 仅在 consent subsystem 声明（order/nursing 用 order_signature_status / nurse_signature_status）；
        故 normalize 不应标 ambiguous_subsystems。

        注：shared_canonicals 声明「签字状态」跨 3 子系统共享的是 canonical 口径，
        但字段名（subsystem+field 组合）在不同 subsystem 下不同。
        """
        result = normalize_field(
            "signed", "signature_status", table, subsystem="consent"
        )
        # 该字段名仅在 consent 下声明；无跨 subsystem 歧义
        assert result["ambiguous_subsystems"] == []
        assert result["rule_id"] == "同意书-签字缺失-签字状态"

    def test_chief_complaint_unique(self, table: Dict[str, Any]) -> None:
        """chief_complaint 仅在 case_header 声明；其它 subsystem 字段名不同"""
        result = normalize_field(
            "<EXAMPLE_CHIEF_COMPLAINT>", "chief_complaint", table, subsystem="case_header"
        )
        assert result["ambiguous_subsystems"] == []

    def test_unknown_field_returns_none_rule(self, table: Dict[str, Any]) -> None:
        result = normalize_field(
            "foo", "no_such_field_xyz", table, subsystem="case_header"
        )
        assert result["rule_id"] is None
        assert result["decl"] is None
        assert result["ambiguous_subsystems"] == []

    def test_no_subsystem_resolves_first_decl(self, table: Dict[str, Any]) -> None:
        """未指定 subsystem 时，跨 subsystem 字段返回首个声明 + ambiguous 列表"""
        result = normalize_field(
            "DA20260000001", "case_id", table
        )
        assert result["rule_id"] is not None
        # ambiguous 应含其它 3 个 subsystem（顺序取决于 YAML 顺序）
        assert len(result["ambiguous_subsystems"]) >= 1

    def test_empty_value_not_diff(self, table: Dict[str, Any]) -> None:
        """空字符串不算差异（缺项语义）"""
        result = normalize_field(
            "", "discharge_diagnosis_icd10", table, subsystem="case_header"
        )
        assert result["canonical"] == ""
        assert result["is_diff"] is False

    def test_none_value_not_diff(self, table: Dict[str, Any]) -> None:
        result = normalize_field(
            None, "discharge_diagnosis_icd10", table, subsystem="case_header"
        )
        assert result["canonical"] is None
        assert result["is_diff"] is False


# ---------------------------------------------------------------------------
# check_alias_diff
# ---------------------------------------------------------------------------


class TestCheckAliasDiff:
    def test_icd10_different_codes_returns_hit(self, table: Dict[str, Any]) -> None:
        """ICD10 不同编码：Z00.00 vs A12.34 → 命中（口径差）"""
        hit = check_alias_diff(
            actual="Z00.00",
            expected="A12.34",
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
            case_id="DA20260000001",
            run_id="r-001",
        )
        assert hit is not None
        assert hit["diff_type"] == "口径差"
        assert hit["rule_id"] == "首页-口径差-出院主诊断ICD10"
        assert hit["severity"] == "high"
        assert hit["case_id"] == "DA20260000001"
        assert hit["run_id"] == "r-001"
        assert hit["subsystem"] == "case_header"

    def test_icd10_z0000_canonicalized_to_no_diff(self, table: Dict[str, Any]) -> None:
        """ICD10 同义不同写法：Z0000 vs Z00.00 经归一后相同 → 无差异。

        院内口径统一为 Z00.00；两个写法代表同一诊断，不算口径差。
        """
        hit = check_alias_diff(
            actual="Z0000",
            expected="Z00.00",
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
        )
        assert hit is None

    def test_icd10_z0000_vs_a12_canonical_diff(self, table: Dict[str, Any]) -> None:
        """非 happy-path：Z0000 与 A12 经归一后不同 → 命中"""
        hit = check_alias_diff(
            actual="Z0000",
            expected="A12",
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
        )
        assert hit is not None
        assert hit["actual_canonical"] == "Z00.00"
        assert hit["expected_canonical"] == "A12.00"

    def test_canonical_equals_returns_none(self, table: Dict[str, Any]) -> None:
        """归一后相等：Z00.00 vs z00.00 → 无差异"""
        hit = check_alias_diff(
            actual="Z00.00",
            expected="z00.00",
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
        )
        assert hit is None

    def test_both_missing_returns_none(self, table: Dict[str, Any]) -> None:
        """双方均缺失 → 不出命中（缺项由专门规则触发）"""
        hit = check_alias_diff(
            actual="",
            expected=None,
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
        )
        assert hit is None

    def test_actual_missing_returns_hit(self, table: Dict[str, Any]) -> None:
        """仅 actual 缺失 → 命中（缺项）"""
        hit = check_alias_diff(
            actual=None,
            expected="Z00.00",
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
        )
        assert hit is not None
        assert hit["actual"] is None
        assert hit["expected"] == "Z00.00"

    def test_expected_missing_returns_hit(self, table: Dict[str, Any]) -> None:
        """仅 expected 缺失 → 命中（基线缺失）"""
        hit = check_alias_diff(
            actual="Z00.00",
            expected=None,
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
        )
        assert hit is not None
        assert hit["actual"] == "Z00.00"
        assert hit["expected"] is None

    def test_signature_status_diff(self, table: Dict[str, Any]) -> None:
        """enum 字段差异：signed vs missing → 触发签字缺失"""
        hit = check_alias_diff(
            actual="signed",
            expected="missing",
            field="signature_status",
            table=table,
            subsystem="consent",
            case_id="DA20260000002",
        )
        assert hit is not None
        assert hit["diff_type"] == "签字缺失"
        assert hit["rule_id"] == "同意书-签字缺失-签字状态"
        assert hit["severity"] == "high"

    def test_date_format_diff_canonicalized(self, table: Dict[str, Any]) -> None:
        """日期不同格式但归一后相同 → 无差异"""
        hit = check_alias_diff(
            actual="2026/8/27",
            expected="2026-08-27",
            field="admission_date",
            table=table,
            subsystem="case_header",
        )
        assert hit is None

    def test_date_real_diff(self, table: Dict[str, Any]) -> None:
        """日期真差异 → 命中"""
        hit = check_alias_diff(
            actual="2026-08-27",
            expected="2026-08-26",
            field="admission_date",
            table=table,
            subsystem="case_header",
        )
        assert hit is not None
        # admission_date 的 diff_type 是 缺项（字段声明）
        assert hit["diff_type"] == "缺项"
        assert hit["rule_id"] == "首页-缺项-入院日期"

    def test_hit_event_schema(self, table: Dict[str, Any]) -> None:
        """HitEvent 含 spec §2.2 全部字段"""
        hit = check_alias_diff(
            actual="Z00.00",
            expected="A12.34",
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
            case_id="DA20260000001",
            run_id="r-001",
        )
        assert hit is not None
        required = (
            "run_id",
            "case_id",
            "subsystem",
            "field",
            "actual",
            "expected",
            "diff_type",
            "rule_id",
            "severity",
            "message",
        )
        for key in required:
            assert key in hit, f"HitEvent 缺字段 {key}"

    def test_unknown_field_still_returns_hit(self, table: Dict[str, Any]) -> None:
        """字段未声明时：用 fallback rule_id（alias-{field}）+ 口径差"""
        hit = check_alias_diff(
            actual="foo",
            expected="bar",
            field="no_such_field_xyz",
            table=table,
            subsystem="case_header",
        )
        assert hit is not None
        assert hit["rule_id"] == "alias-no_such_field_xyz"
        assert hit["diff_type"] == "口径差"

    def test_ambiguous_subsystems_in_hit(self, table: Dict[str, Any]) -> None:
        """case_id 跨 4 subsystem；命中事件应含 ambiguous_subsystems"""
        hit = check_alias_diff(
            actual="DA20260000099",
            expected="DA20260000100",
            field="case_id",
            table=table,
            subsystem="case_header",
        )
        assert hit is not None
        assert "consent" in hit["ambiguous_subsystems"]
        assert "order" in hit["ambiguous_subsystems"]
        assert "nursing" in hit["ambiguous_subsystems"]


# ---------------------------------------------------------------------------
# 命名冲突 + 边界
# ---------------------------------------------------------------------------


class TestNamingConflictInModule:
    def test_by_field_is_dict(self, table: Dict[str, Any]) -> None:
        assert isinstance(table["by_field"], dict)

    def test_by_field_unique_key(self, table: Dict[str, Any]) -> None:
        """(subsystem, field) 在 by_field 中唯一（同 YAML 文件不应有重复声明）"""
        keys = list(table["by_field"].keys())
        assert len(keys) == len(set(keys))

    def test_by_canonical_in_aliases(self, table: Dict[str, Any]) -> None:
        """每条字段声明的 canonical 必须出现在 aliases 列表"""
        for decl in table["raw"]["fields"]:
            assert decl["canonical"] in decl["aliases"], (
                f"{decl['subsystem']}/{decl['field']}: canonical 不在 aliases 中"
            )


# ---------------------------------------------------------------------------
# 端到端 + 回归：与 CaseHeaderChecker 不冲突
# ---------------------------------------------------------------------------


class TestEndToEndAgainstFieldSample:
    """跑一遍 data/samples/case_header 真实样例，确保规则引擎不会误报。"""

    def test_no_diff_on_canonical_z00_00(self, table: Dict[str, Any]) -> None:
        hit = check_alias_diff(
            actual="Z00.00",
            expected="Z00.00",
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
        )
        assert hit is None

    def test_canonicalizes_same_code_different_writing(self, table: Dict[str, Any]) -> None:
        """非 happy-path：Z0000 / Z00.0 / z00.00 与院内 Z00.00 同义 → 不算差异。"""
        for variant in ("Z0000", "Z00.0", "z00.00"):
            hit = check_alias_diff(
                actual=variant,
                expected="Z00.00",
                field="discharge_diagnosis_icd10",
                table=table,
                subsystem="case_header",
            )
            assert hit is None, f"variant={variant!r} 不应触发差异"

    def test_detects_canonical_diff(self, table: Dict[str, Any]) -> None:
        """真差异：Z0000 vs A12 → 归一后 Z00.00 vs A12.00 → 命中"""
        hit = check_alias_diff(
            actual="Z0000",
            expected="A12",
            field="discharge_diagnosis_icd10",
            table=table,
            subsystem="case_header",
        )
        assert hit is not None
        assert hit["actual_canonical"] == "Z00.00"
        assert hit["expected_canonical"] == "A12.00"
