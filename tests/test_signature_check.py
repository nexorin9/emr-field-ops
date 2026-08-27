"""tests/test_signature_check.py — T19 规则引擎（三）签字缺失 + 签字过期检测

覆盖（spec §3 / §4 命中归因确定性 + spec § README 验收故事）：
  - is_signature_missing:
      * status 字段缺失 / None / 空字符串
      * status 不在白名单内（口径异常 → 判缺失）
      * status = "missing" / "unsigned" → 缺失
      * status = "signed" 但 signed_by 缺失（虚假签字）
      * status = "signed" + signed_by 存在 → 不缺失
      * 自定义 status_field（如 order_signature_status / nurse_signature_status）
  - is_signature_expired:
      * valid_until < as_of_date              → 过期
      * valid_until == as_of_date             → 当日有效（边界含端点）
      * valid_until > as_of_date              → 未过期
      * valid_until 缺失 / 非 ISO              → 不判过期（视为未过期，由缺项规则报）
      * as_of_ts 非 ISO                        → 不判过期
      * as_of_ts 含时分秒（YYYY-MM-DDTHH:MM:SS）→ 按当日 00:00:00 判定
      * 自定义 valid_until_field
  - check_signature:
      * 缺失命中 rule_id_missing + diff_type=签字缺失 + severity=high
      * 过期命中 rule_id_expired + diff_type=签字缺失 + severity=mid
      * 补签重排命中 rule_id_reorder + diff_type=时间序冲突 + severity=high
      * 全 OK → None
      * HitEvent 字段口径完整（run_id / ts / subsystem / case_id / field /
        actual / expected / diff_type / rule_id / severity / message）
      * 多 subsystem（emr_consent / emr_order / emr_nursing）配置

非 happy-path 用例（任务硬要求 ≥1 条）：
  - 补签重排：signed_at 晚于 valid_until 末日 23:59:59（时序不合）
  - 跨日判定：signed_at 早于 as_of_date，但 valid_until < as_of_date（仍报过期）
  - 过期阈值边界：valid_until == as_of_date 视为当日有效（不报过期）
  - 状态别名：signature_status = "unsigned" / "missing"（判缺失）
  - 虚假签字：signature_status = "signed" 但 signed_by = null（判缺失）
"""
from __future__ import annotations

import pytest

from emr_field_ops.rules.signature_check import (
    DEFAULT_SIGNATURE_STATUS_VALUES,
    check_signature,
    is_signature_expired,
    is_signature_missing,
)


# ============================================================================
# 默认 rule fixture（emr_consent 对应规则，对齐 field_aliases.yaml）
# ============================================================================


@pytest.fixture
def consent_rule() -> dict:
    """知情同意书签字规则（与 field_aliases.yaml 中 同意书-* 字段对齐）。"""
    return {
        "status_field": "signature_status",
        "signed_by_field": "signed_by",
        "valid_until_field": "valid_until",
        "signed_at_field": "signed_at",
        "rule_id_missing": "同意书-签字缺失-签字状态",
        "rule_id_expired": "同意书-签字缺失-签字过期",
        "rule_id_reorder": "同意书-签字缺失-签字时间",
        "diff_type": "签字缺失",
        "severity_missing": "high",
        "severity_expired": "mid",
        "severity_reorder": "high",
    }


@pytest.fixture
def order_rule() -> dict:
    """医嘱签字规则（与 field_aliases.yaml 中 医嘱-* 字段对齐）。"""
    return {
        "status_field": "order_signature_status",
        "signed_by_field": "order_signed_by",
        "valid_until_field": "order_valid_until",
        "rule_id_missing": "医嘱-签字缺失-签字状态",
        "rule_id_expired": "医嘱-签字缺失-签字过期",
        "diff_type": "签字缺失",
    }


# ============================================================================
# is_signature_missing 测试（10 例）
# ============================================================================


class TestIsSignatureMissing:
    """is_signature_missing 判定 record 中的签字是否缺失。"""

    def test_status_missing_returns_true(self):
        # 字段不存在
        assert is_signature_missing({"case_id": "DA001"}) is True

    def test_status_none_returns_true(self):
        assert is_signature_missing({"signature_status": None}) is True

    def test_status_empty_string_returns_true(self):
        assert is_signature_missing({"signature_status": ""}) is True

    def test_status_whitespace_returns_true(self):
        assert is_signature_missing({"signature_status": "   "}) is True

    def test_status_missing_value_returns_true(self):
        assert is_signature_missing({"signature_status": "missing"}) is True

    def test_status_unsigned_returns_true(self):
        assert is_signature_missing({"signature_status": "unsigned"}) is True

    def test_status_out_of_enum_returns_true(self):
        """非 happy-path：状态不在白名单内 → 视为缺失（口径异常）。"""
        assert (
            is_signature_missing({"signature_status": "in_progress"})
            is True
        )

    def test_status_signed_without_signed_by_returns_true(self):
        """非 happy-path：虚假签字（status=signed 但 signed_by=null）。"""
        record = {
            "signature_status": "signed",
            "signed_by": None,
        }
        assert is_signature_missing(record) is True

    def test_status_signed_with_signed_by_returns_false(self):
        record = {
            "signature_status": "signed",
            "signed_by": "D1234",
        }
        assert is_signature_missing(record) is False

    def test_custom_status_field_for_order(self):
        """医嘱子系统使用 order_signature_status 字段名。"""
        record = {"order_signature_status": "signed", "order_signed_by": "D5678"}
        assert (
            is_signature_missing(
                record,
                status_field="order_signature_status",
                signed_by_field="order_signed_by",
            )
            is False
        )

    def test_custom_status_field_for_nursing_unsigned(self):
        """护理子系统使用 nurse_signature_status 字段名，状态 unsigned。"""
        record = {"nurse_signature_status": "unsigned"}
        assert (
            is_signature_missing(
                record,
                status_field="nurse_signature_status",
            )
            is True
        )

    def test_non_dict_record_returns_true(self):
        """非 Mapping 输入视为缺失（让上层 fail-fast）。"""
        assert is_signature_missing(None) is True
        assert is_signature_missing("not-a-dict") is True


# ============================================================================
# is_signature_expired 测试（10 例）
# ============================================================================


class TestIsSignatureExpired:
    """is_signature_expired 判定 record 中的签字是否过期。"""

    def test_valid_until_before_as_of_date_returns_true(self):
        """非 happy-path：valid_until 早于 as_of_date（已过期）。"""
        record = {"valid_until": "2026-08-10"}
        assert is_signature_expired(record, "2026-08-15") is True

    def test_valid_until_equal_to_as_of_date_returns_false(self):
        """非 happy-path：valid_until == as_of_date 当日有效（边界含端点）。"""
        record = {"valid_until": "2026-08-15"}
        assert is_signature_expired(record, "2026-08-15") is False

    def test_valid_until_after_as_of_date_returns_false(self):
        record = {"valid_until": "2026-08-20"}
        assert is_signature_expired(record, "2026-08-15") is False

    def test_valid_until_missing_returns_false(self):
        """缺项 → 不判过期（由缺项规则报）。"""
        record = {"case_id": "DA001"}
        assert is_signature_expired(record, "2026-08-15") is False

    def test_valid_until_non_iso_returns_false(self):
        """非 ISO → 不判过期。"""
        record = {"valid_until": "not-a-date"}
        assert is_signature_expired(record, "2026-08-15") is False

    def test_valid_until_slash_format_returns_false(self):
        """斜杠日期非 ISO YYYY-MM-DD → 不判过期（spec §2 口径严格）。"""
        record = {"valid_until": "2026/08/10"}
        assert is_signature_expired(record, "2026-08-15") is False

    def test_as_of_ts_non_iso_returns_false(self):
        record = {"valid_until": "2026-08-10"}
        assert is_signature_expired(record, "not-a-date") is False

    def test_as_of_ts_with_time_uses_date_part(self):
        """as_of_ts 含时分秒 → 按当日 00:00:00 判定（不含时分秒）。"""
        record = {"valid_until": "2026-08-15"}
        assert is_signature_expired(record, "2026-08-15T10:32:11") is False

    def test_custom_valid_until_field_for_order(self):
        """医嘱子系统使用 order_valid_until 字段名。"""
        record = {"order_valid_until": "2026-08-10"}
        assert (
            is_signature_expired(
                record, "2026-08-15", valid_until_field="order_valid_until"
            )
            is True
        )

    def test_invalid_date_returns_false(self):
        """invalid date → 不抛错，按 False 处理。"""
        record = {"valid_until": "2026-13-45"}  # 非法日期
        assert is_signature_expired(record, "2026-08-15") is False

    def test_non_dict_record_returns_false(self):
        assert is_signature_expired(None, "2026-08-15") is False


# ============================================================================
# check_signature · 缺失判定测试（10 例）
# ============================================================================


class TestCheckSignatureMissing:
    """check_signature 触发「签字缺失」路径。"""

    def test_missing_status_returns_hit(self, consent_rule):
        hit = check_signature(
            {"case_id": "DA001"},
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-001", case_id="DA001", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["diff_type"] == "签字缺失"
        assert hit["rule_id"] == "同意书-签字缺失-签字状态"
        assert hit["field"] == "signature_status"
        assert hit["actual"] is None
        assert hit["severity"] == "high"
        assert "缺失" in hit["message"]

    def test_status_unsigned_returns_hit(self, consent_rule):
        hit = check_signature(
            {"signature_status": "unsigned"},
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-002", case_id="DA002", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["actual"] == "unsigned"
        assert hit["expected"] == "signed"

    def test_status_missing_returns_hit(self, consent_rule):
        hit = check_signature(
            {"signature_status": "missing"},
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-003", case_id="DA003", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["actual"] == "missing"

    def test_status_out_of_enum_returns_hit(self, consent_rule):
        """非 happy-path：状态不在白名单内 → 口径异常。"""
        hit = check_signature(
            {"signature_status": "in_progress"},
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-004", case_id="DA004", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["actual"] == "in_progress"
        assert "白名单" in hit["message"]

    def test_signed_without_signed_by_returns_hit(self, consent_rule):
        """非 happy-path：虚假签字（signed + signed_by=null）。"""
        hit = check_signature(
            {"signature_status": "signed", "signed_by": None},
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-005", case_id="DA005", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["field"] == "signed_by"
        assert hit["actual"] is None
        assert "虚假签字" in hit["message"]

    def test_missing_hit_has_required_fields(self, consent_rule):
        """缺失命中事件字段口径与 spec §2.2 HitEvent 完全一致。"""
        hit = check_signature(
            {"signature_status": "unsigned"},
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-006", case_id="DA006", subsystem="emr_consent",
        )
        assert hit is not None
        required = {
            "run_id", "ts", "subsystem", "case_id", "field",
            "actual", "expected", "diff_type", "rule_id",
            "severity", "message",
        }
        assert required <= set(hit.keys())
        assert hit["run_id"] == "r-006"
        assert hit["case_id"] == "DA006"
        assert hit["subsystem"] == "emr_consent"


# ============================================================================
# check_signature · 过期判定测试（6 例）
# ============================================================================


class TestCheckSignatureExpired:
    """check_signature 触发「签字过期」路径。"""

    def test_expired_returns_hit(self, consent_rule):
        """非 happy-path：valid_until 早于 as_of_date。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-10",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-010", case_id="DA010", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["diff_type"] == "签字缺失"
        assert hit["rule_id"] == "同意书-签字缺失-签字过期"
        assert hit["field"] == "valid_until"
        assert hit["actual"] == "2026-08-10"
        assert hit["expected"] == ">= 2026-08-15"
        assert hit["severity"] == "mid"
        assert "已过期" in hit["message"]

    def test_not_expired_returns_none(self, consent_rule):
        """valid_until >= as_of_date → 未过期，不出命中。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-20",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-011", case_id="DA011", subsystem="emr_consent",
        )
        assert hit is None

    def test_valid_until_equals_as_of_date_returns_none(self, consent_rule):
        """非 happy-path：valid_until == as_of_date 当日有效（边界含端点）。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-15",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-012", case_id="DA012", subsystem="emr_consent",
        )
        assert hit is None

    def test_missing_valid_until_returns_none_when_status_signed(self, consent_rule):
        """缺项 → 由缺项规则报，check_signature 不报过期。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-013", case_id="DA013", subsystem="emr_consent",
        )
        assert hit is None

    def test_expired_then_reorder_returns_expired_first(self, consent_rule):
        """缺失判定在前；过期判定在后。补签重排仅在状态为 signed 且 valid_until 已存在时。

        当 valid_until 过期时仍报过期（与补签重排可能并存），但优先级为 缺失 > 过期 > 补签重排。
        """
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-10",  # 已过期
                "signed_at": "2026-08-20T10:00:00",  # 晚于 valid_until 末日（补签重排）
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-014", case_id="DA014", subsystem="emr_consent",
        )
        # 优先级：过期在前（已过期）
        assert hit is not None
        assert hit["rule_id"] == "同意书-签字缺失-签字过期"

    def test_expired_with_datetime_as_of_ts(self, consent_rule):
        """as_of_ts 含时分秒 → 按当日 00:00:00 判定过期。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-15",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15T23:59:59",  # 当日 23:59:59 → valid_until 当日有效
            run_id="r-015", case_id="DA015", subsystem="emr_consent",
        )
        # 当日有效 → 不报过期
        assert hit is None


# ============================================================================
# check_signature · 补签重排判定测试（5 例）
# ============================================================================


class TestCheckSignatureReorder:
    """check_signature 触发「补签重排」路径。"""

    def test_signed_at_after_valid_until_returns_hit(self, consent_rule):
        """非 happy-path：签字时间晚于有效期末日 → 补签重排。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-15",
                "signed_at": "2026-08-20T10:00:00",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-020", case_id="DA020", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["diff_type"] == "时间序冲突"
        assert hit["rule_id"] == "同意书-签字缺失-签字时间"
        assert hit["field"] == "signed_at"
        assert hit["actual"] == "2026-08-20T10:00:00"
        assert hit["severity"] == "high"
        assert "补签重排" in hit["message"]

    def test_signed_at_exactly_at_valid_until_end_returns_none(self, consent_rule):
        """边界：signed_at == valid_until 末日 23:59:59 视为合规（不报）。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-15",
                "signed_at": "2026-08-15T23:59:59",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-021", case_id="DA021", subsystem="emr_consent",
        )
        assert hit is None

    def test_signed_at_before_valid_until_returns_none(self, consent_rule):
        """正常签字：signed_at 早于 valid_until。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-20",
                "signed_at": "2026-08-10T10:00:00",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-022", case_id="DA022", subsystem="emr_consent",
        )
        assert hit is None

    def test_signed_at_non_iso_returns_none(self, consent_rule):
        """signed_at 格式非 ISO → 不报补签重排（无法判定）。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-15",
                "signed_at": "not-a-datetime",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-023", case_id="DA023", subsystem="emr_consent",
        )
        assert hit is None

    def test_signed_at_missing_returns_none(self, consent_rule):
        """signed_at 缺失 → 不报补签重排（缺项由其它规则报）。"""
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-15",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-024", case_id="DA024", subsystem="emr_consent",
        )
        assert hit is None


# ============================================================================
# check_signature · 全合规测试（3 例）
# ============================================================================


class TestCheckSignatureAllGood:
    """check_signature 在签字合规时返回 None。"""

    def test_all_good_returns_none(self, consent_rule):
        hit = check_signature(
            {
                "signature_status": "signed",
                "signed_by": "D1234",
                "valid_until": "2026-08-20",
                "signed_at": "2026-08-10T10:00:00",
            },
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-030", case_id="DA030", subsystem="emr_consent",
        )
        assert hit is None

    def test_empty_record_triggers_missing_path(self, consent_rule):
        """空 record → 缺失路径触发（status 字段缺失 → 视为缺失）。"""
        hit = check_signature(
            {},
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-031", case_id="DA031", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["diff_type"] == "签字缺失"
        assert hit["field"] == "signature_status"
        assert hit["actual"] is None

    def test_non_dict_record_returns_none(self, consent_rule):
        """非 Mapping 输入 → 返回 None（fail-fast 由上层处理）。"""
        hit = check_signature(
            None,
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-032", case_id="DA032", subsystem="emr_consent",
        )
        assert hit is None


# ============================================================================
# check_signature · 多子系统适配（4 例）
# ============================================================================


class TestCheckSignatureMultiSubsystem:
    """check_signature 支持多子系统（order / nursing）配置。"""

    def test_order_subsystem_uses_order_fields(self, order_rule):
        """医嘱子系统：使用 order_signature_status / order_valid_until。"""
        hit = check_signature(
            {"order_signature_status": "unsigned"},
            rule=order_rule,
            as_of_ts="2026-08-15",
            run_id="r-040", case_id="DA040", subsystem="emr_order",
        )
        assert hit is not None
        assert hit["rule_id"] == "医嘱-签字缺失-签字状态"
        assert hit["subsystem"] == "emr_order"

    def test_order_expired_uses_order_valid_until(self, order_rule):
        hit = check_signature(
            {
                "order_signature_status": "signed",
                "order_signed_by": "D5678",
                "order_valid_until": "2026-08-10",
            },
            rule=order_rule,
            as_of_ts="2026-08-15",
            run_id="r-041", case_id="DA041", subsystem="emr_order",
        )
        assert hit is not None
        assert hit["field"] == "order_valid_until"
        assert hit["rule_id"] == "医嘱-签字缺失-签字过期"

    def test_nursing_signed_without_signed_by(self):
        """护理子系统：使用 nurse_signature_status。"""
        nursing_rule = {
            "status_field": "nurse_signature_status",
            "signed_by_field": "nurse_signed_by",
            "valid_until_field": "nurse_valid_until",
            "rule_id_missing": "护理-签字缺失-签字状态",
            "rule_id_expired": "护理-签字缺失-签字过期",
            "diff_type": "签字缺失",
        }
        hit = check_signature(
            {"nurse_signature_status": "signed"},  # signed_by 缺失
            rule=nursing_rule,
            as_of_ts="2026-08-15",
            run_id="r-042", case_id="DA042", subsystem="emr_nursing",
        )
        assert hit is not None
        assert hit["rule_id"] == "护理-签字缺失-签字状态"
        assert hit["subsystem"] == "emr_nursing"

    def test_default_signature_status_values_constant(self):
        """模块导出 DEFAULT_SIGNATURE_STATUS_VALUES 与 field_aliases.yaml 白名单对齐。"""
        assert DEFAULT_SIGNATURE_STATUS_VALUES == ("signed", "unsigned", "missing")


# ============================================================================
# 端到端测试（4 例）
# ============================================================================


class TestEndToEnd:
    """真实场景串联：合规 / 缺失 / 过期 / 补签重排。"""

    def test_happy_path_consent_record(self, consent_rule):
        """完整合规的同意书记录 → 无命中。"""
        record = {
            "case_id": "DA100",
            "consent_id": "SQ12345678",
            "signature_status": "signed",
            "signed_by": "D1234",
            "signed_at": "2026-08-10T10:00:00",
            "valid_until": "2026-08-30",
        }
        hit = check_signature(
            record,
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-100", case_id="DA100", subsystem="emr_consent",
        )
        assert hit is None

    def test_consent_unsigned_returns_missing_hit(self, consent_rule):
        """同意书 unsigned → 触发签字缺失。"""
        record = {
            "case_id": "DA101",
            "consent_id": "SQ12345678",
            "signature_status": "unsigned",
        }
        hit = check_signature(
            record,
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-101", case_id="DA101", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["diff_type"] == "签字缺失"
        assert hit["rule_id"] == "同意书-签字缺失-签字状态"

    def test_consent_expired_returns_expired_hit(self, consent_rule):
        """同意书 valid_until 早于 as_of_date → 触发签字过期。"""
        record = {
            "case_id": "DA102",
            "consent_id": "SQ12345678",
            "signature_status": "signed",
            "signed_by": "D1234",
            "signed_at": "2026-07-25T10:00:00",
            "valid_until": "2026-08-10",
        }
        hit = check_signature(
            record,
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-102", case_id="DA102", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["diff_type"] == "签字缺失"
        assert hit["rule_id"] == "同意书-签字缺失-签字过期"
        assert hit["severity"] == "mid"

    def test_consent_reorder_returns_time_conflict_hit(self, consent_rule):
        """同意书 signed_at > valid_until 末日 → 触发补签重排。"""
        record = {
            "case_id": "DA103",
            "consent_id": "SQ12345678",
            "signature_status": "signed",
            "signed_by": "D1234",
            "signed_at": "2026-08-20T10:00:00",  # 晚于 valid_until 末日
            "valid_until": "2026-08-15",  # 未过期但补签重排
        }
        hit = check_signature(
            record,
            rule=consent_rule,
            as_of_ts="2026-08-15",
            run_id="r-103", case_id="DA103", subsystem="emr_consent",
        )
        assert hit is not None
        assert hit["diff_type"] == "时间序冲突"
        assert hit["rule_id"] == "同意书-签字缺失-签字时间"
        assert hit["severity"] == "high"