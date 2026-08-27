"""tests.test_schemas — Pydantic v2 schema 单测（T26）

覆盖：
  - 7 个枚举值完整 + 合法性校验 + 与工厂 / 状态机对齐
  - RunConfig / RunState / HitEvent / TicketItem / Ticket 构造 + JSON 序列化往返
  - 字段缺失 / 非法值抛 ValidationError
  - JSON Schema 导出（model_json_schema）字段集
  - get_factory_alignment 报告 schema 与 CheckerFactory 严格对齐
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import pytest
from pydantic import ValidationError

from emr_field_ops.audit import AuditAction as AuditActionFromAudit
from emr_field_ops.factory import CheckerFactory
from emr_field_ops.schemas import (
    AuditAction,
    CheckType,
    DiffType,
    HitEvent,
    LoginType,
    RunConfig,
    RunState,
    Severity,
    Subsystem,
    Ticket,
    TicketItem,
    TicketStatus,
    TimeWindow,
    get_factory_alignment,
)
from emr_field_ops.state import RunStatus as RunStatusFromState
from emr_field_ops.state import TicketStatus as TicketStatusFromState

# ---------------------------------------------------------------------------
# 枚举
# ---------------------------------------------------------------------------


class TestSubsystemEnum:
    """Subsystem 枚举 + 与 CheckerFactory 对齐"""

    def test_all_four_subsystems_defined(self) -> None:
        assert Subsystem.values() == [
            "emr_case首页",
            "emr_consent",
            "emr_order",
            "emr_nursing",
        ]

    def test_is_valid(self) -> None:
        assert Subsystem.is_valid("emr_case首页") is True
        assert Subsystem.is_valid("emr_consent") is True
        assert Subsystem.is_valid("emr_unknown") is False
        assert Subsystem.is_valid("") is False

    def test_from_string_ok(self) -> None:
        assert Subsystem.from_string("emr_order") is Subsystem.ORDER

    def test_from_string_error_includes_available(self) -> None:
        with pytest.raises(ValueError) as exc:
            Subsystem.from_string("emr_unknown")
        assert "emr_unknown" in str(exc.value)
        assert "emr_case首页" in str(exc.value)

    def test_factory_alignment_strict(self) -> None:
        report = get_factory_alignment()
        assert report["aligned"] is True, report
        assert report["missing_in_factory"] == []
        assert report["missing_in_schema"] == []

    def test_each_subsystem_has_factory_checker(self) -> None:
        """每个 schema subsystem 都能从 CheckerFactory 拿到核对器"""
        for sub in Subsystem:
            checker_cls = CheckerFactory.create_checker(sub.value)
            assert checker_cls.subsystem == sub.value


class TestCheckTypeEnum:
    """CheckType（spec §2.1 crawl_type）"""

    def test_three_values(self) -> None:
        assert {c.value for c in CheckType} == {"search", "detail", "creator"}

    def test_default_is_search(self) -> None:
        cfg = RunConfig(
            subsystems=[Subsystem.CASE_HEADER.value],
            ids=["DA20260000001"],
        )
        assert cfg.crawl_type is CheckType.SEARCH


class TestLoginTypeEnum:
    """LoginType（spec §2.1 login_type）"""

    def test_three_values(self) -> None:
        assert {l.value for l in LoginType} == {"sso", "account", "qrcode"}

    def test_default_is_sso(self) -> None:
        cfg = RunConfig(
            subsystems=[Subsystem.CASE_HEADER.value],
            ids=["DA20260000001"],
        )
        assert cfg.login_type is LoginType.SSO


class TestDiffTypeEnum:
    """DiffType（spec §2.2 / §3，5 种差异类型）"""

    def test_five_values(self) -> None:
        assert {d.value for d in DiffType} == {
            "缺项",
            "口径差",
            "时间序冲突",
            "签字缺失",
            "版本不一致",
        }


class TestSeverityEnum:
    """Severity（spec §2.2，3 级）"""

    def test_three_values(self) -> None:
        assert {s.value for s in Severity} == {"high", "mid", "low"}


class TestReexportedEnums:
    """AuditAction / RunStatus / TicketStatus re-export 对齐"""

    def test_audit_action_same_as_audit_module(self) -> None:
        assert AuditAction is AuditActionFromAudit
        assert AuditAction.START_CHECK.value == "START_CHECK"
        assert AuditAction.EXPORT_TICKET.value == "EXPORT_TICKET"
        assert AuditAction.RUN_SUMMARY.value == "RUN_SUMMARY"
        assert AuditAction.ALIAS_TABLE_VALIDATE.value == "ALIAS_TABLE_VALIDATE"

    def test_run_status_same_as_state_module(self) -> None:
        assert RunStatusFromState is not None
        # RunStatus 在 schemas 里 re-export
        from emr_field_ops.schemas import RunStatus as RunStatusSchema

        assert {s.value for s in RunStatusSchema} == {
            "pending",
            "running",
            "done",
            "partial_fail",
            "cancelled",
        }

    def test_ticket_status_same_as_state_module(self) -> None:
        assert {s.value for s in TicketStatus} == {
            "pending",
            "confirmed",
            "rejected",
            "written_back",
        }
        assert TicketStatus.PENDING is TicketStatusFromState.PENDING
        assert TicketStatus.WRITTEN_BACK is TicketStatusFromState.WRITTEN_BACK


# ---------------------------------------------------------------------------
# RunConfig
# ---------------------------------------------------------------------------


def _minimal_run_config_dict(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "subsystems": ["emr_case首页", "emr_consent"],
        "ids": ["DA20260000001", "DA20260000002"],
    }
    base.update(overrides)
    return base


class TestRunConfig:
    def test_minimal_construct_ok(self) -> None:
        cfg = RunConfig(**_minimal_run_config_dict())
        assert cfg.subsystems == [Subsystem.CASE_HEADER, Subsystem.CONSENT]
        assert cfg.ids == ["DA20260000001", "DA20260000002"]
        assert cfg.crawl_type is CheckType.SEARCH
        assert cfg.login_type is LoginType.SSO
        assert cfg.ruleset_version == "rs-v1"
        assert cfg.keywords == []
        assert cfg.run_id is None
        assert cfg.time_window.from_ is None
        assert cfg.time_window.to is None

    def test_with_all_fields(self) -> None:
        cfg = RunConfig(
            run_id="r-2026-08-27-001",
            subsystems=["emr_case首页"],
            ids=["DA20260000001"],
            time_window={"from": "2026-08-01", "to": "2026-08-27"},
            login_type="account",
            crawl_type="detail",
            keywords=["首页缺项", "签字缺失"],
            ruleset_version="rs-v3",
        )
        assert cfg.run_id == "r-2026-08-27-001"
        assert cfg.time_window.from_ == "2026-08-01"
        assert cfg.time_window.to == "2026-08-27"
        assert cfg.login_type is LoginType.ACCOUNT
        assert cfg.crawl_type is CheckType.DETAIL
        assert cfg.keywords == ["首页缺项", "签字缺失"]
        assert cfg.ruleset_version == "rs-v3"

    def test_empty_subsystems_rejected(self) -> None:
        with pytest.raises(ValidationError) as exc:
            RunConfig(subsystems=[], ids=["DA20260000001"])
        assert "subsystems" in str(exc.value)

    def test_empty_ids_rejected(self) -> None:
        with pytest.raises(ValidationError) as exc:
            RunConfig(subsystems=["emr_case首页"], ids=[])
        assert "ids" in str(exc.value)

    def test_unknown_subsystem_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RunConfig(subsystems=["emr_unknown"], ids=["DA20260000001"])

    def test_json_round_trip(self) -> None:
        cfg = RunConfig(**_minimal_run_config_dict())
        s = cfg.model_dump_json(by_alias=True)
        restored = RunConfig.model_validate_json(s)
        assert restored == cfg

    def test_to_legacy_dict_compatible_with_router(self) -> None:
        """to_legacy_dict 输出格式应与 api/routers/check.py 的 payload 兼容"""
        cfg = RunConfig(
            run_id="r-2026-08-27-001",
            subsystems=["emr_case首页"],
            ids=["DA20260000001"],
            time_window={"from": "2026-08-01", "to": "2026-08-27"},
            login_type="sso",
            crawl_type="search",
            keywords=[],
            ruleset_version="rs-v1",
        )
        legacy = cfg.to_legacy_dict()
        # 路由器代码 payload.get("subsystems") / payload.get("time_window") 等
        assert legacy["subsystems"] == ["emr_case首页"]
        assert legacy["ids"] == ["DA20260000001"]
        assert legacy["time_window"] == {"from": "2026-08-01", "to": "2026-08-27"}
        assert legacy["login_type"] == "sso"
        assert legacy["crawl_type"] == "search"
        assert legacy["keywords"] == []
        assert legacy["ruleset_version"] == "rs-v1"
        assert legacy["run_id"] == "r-2026-08-27-001"


# ---------------------------------------------------------------------------
# RunState
# ---------------------------------------------------------------------------


class TestRunState:
    def test_minimal_construct_ok(self) -> None:
        state = RunState(run_id="r-2026-08-27-001")
        assert state.run_id == "r-2026-08-27-001"
        assert state.status is RunStatusFromState.PENDING
        assert state.hits_total == 0
        assert state.total_cases == 0
        assert state.failed_subsystems == []
        assert state.started_at is None
        assert state.finished_at is None

    def test_full_construct_ok(self) -> None:
        state = RunState(
            run_id="r-001",
            status="done",
            subsystems=["emr_case首页", "emr_consent"],
            ids=["DA20260000001"],
            total_cases=2,
            started_at="2026-08-27T10:00:00+00:00",
            finished_at="2026-08-27T10:01:00+00:00",
            hits_total=8,
            failed_subsystems=[],
        )
        assert state.status is RunStatusFromState.DONE
        assert state.total_cases == 2
        assert state.hits_total == 8

    def test_hits_total_must_be_non_negative(self) -> None:
        with pytest.raises(ValidationError):
            RunState(run_id="r-001", hits_total=-1)

    def test_invalid_status_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RunState(run_id="r-001", status="not_a_real_status")

    def test_json_round_trip(self) -> None:
        state = RunState(
            run_id="r-001",
            status="running",
            subsystems=["emr_case首页"],
            ids=["DA20260000001"],
            total_cases=1,
            hits_total=3,
        )
        s = state.model_dump_json()
        restored = RunState.model_validate_json(s)
        assert restored == state


# ---------------------------------------------------------------------------
# HitEvent
# ---------------------------------------------------------------------------


def _hit_dict(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "run_id": "r-2026-08-27-001",
        "ts": "2026-08-27T10:32:11+00:00",
        "subsystem": "emr_case首页",
        "case_id": "DA20260000001",
        "field": "出院主诊断ICD10",
        "actual": "Z0000",
        "expected": "Z00.00",
        "diff_type": "口径差",
        "rule_id": "首页-口径差-出院主诊断ICD10",
        "severity": "high",
    }
    base.update(overrides)
    return base


class TestHitEvent:
    def test_minimal_construct_ok(self) -> None:
        hit = HitEvent(**_hit_dict())
        assert hit.run_id == "r-2026-08-27-001"
        assert hit.subsystem == "emr_case首页"
        assert hit.diff_type is DiffType.ALIAS_DIFF
        assert hit.severity is Severity.HIGH
        assert hit.message is None

    def test_with_optional_message(self) -> None:
        hit = HitEvent(**_hit_dict(message="Z0000 与院内口径 Z00.00 不一致"))
        assert hit.message == "Z0000 与院内口径 Z00.00 不一致"

    def test_all_five_diff_types_construct(self) -> None:
        for dt in DiffType:
            hit = HitEvent(**_hit_dict(diff_type=dt.value))
            assert hit.diff_type is dt

    def test_all_three_severities_construct(self) -> None:
        for s in Severity:
            hit = HitEvent(**_hit_dict(severity=s.value))
            assert hit.severity is s

    def test_missing_required_field_rejected(self) -> None:
        d = _hit_dict()
        del d["case_id"]
        with pytest.raises(ValidationError) as exc:
            HitEvent(**d)
        assert "case_id" in str(exc.value)

    def test_missing_run_id_rejected(self) -> None:
        d = _hit_dict()
        del d["run_id"]
        with pytest.raises(ValidationError):
            HitEvent(**d)

    def test_invalid_diff_type_rejected(self) -> None:
        with pytest.raises(ValidationError):
            HitEvent(**_hit_dict(diff_type="非法差异类型"))

    def test_invalid_severity_rejected(self) -> None:
        with pytest.raises(ValidationError):
            HitEvent(**_hit_dict(severity="critical"))

    def test_json_round_trip(self) -> None:
        hit = HitEvent(**_hit_dict(message="rule X"))
        s = hit.model_dump_json()
        restored = HitEvent.model_validate_json(s)
        assert restored == hit

    def test_model_dump_returns_dict_compatible_with_jsonl(self) -> None:
        """dump 后的 dict 可直接 json.dumps 写入 hits/<subsystem>.jsonl"""
        hit = HitEvent(**_hit_dict())
        d = hit.model_dump()
        line = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
        # 反向解析回 dict 字段一致
        restored = json.loads(line)
        assert restored["run_id"] == "r-2026-08-27-001"
        assert restored["diff_type"] == "口径差"
        assert restored["severity"] == "high"

    def test_extra_field_rejected(self) -> None:
        with pytest.raises(ValidationError):
            HitEvent(**_hit_dict(unknown_extra_field="surprise"))

    def test_compatible_with_emit_hit_dict_shape(self) -> None:
        """HitEvent 应能直接校验 emit_hit 返回的 dict（11 个必含字段）"""
        emit_hit_dict: Dict[str, Any] = {
            "run_id": "r-001",
            "ts": "2026-08-27T10:32:11+00:00",
            "subsystem": "emr_consent",
            "case_id": "DA20260000002",
            "field": "签字状态",
            "actual": "missing",
            "expected": "signed",
            "diff_type": "签字缺失",
            "rule_id": "同意书-签字缺失-签字状态",
            "severity": "high",
        }
        hit = HitEvent.model_validate(emit_hit_dict)
        assert hit.subsystem == "emr_consent"
        assert hit.diff_type is DiffType.SIGNATURE_MISSING


# ---------------------------------------------------------------------------
# TicketItem
# ---------------------------------------------------------------------------


class TestTicketItem:
    def test_minimal_all_none(self) -> None:
        item = TicketItem()
        assert item.field is None
        assert item.actual is None
        assert item.expected is None
        assert item.diff_type is None
        assert item.rule_id is None
        assert item.severity is None
        assert item.subsystem is None

    def test_full_construct(self) -> None:
        item = TicketItem(
            subsystem="emr_case首页",
            field="出院主诊断ICD10",
            actual="Z0000",
            expected="Z00.00",
            diff_type="口径差",
            rule_id="首页-口径差-出院主诊断ICD10",
            severity="high",
        )
        assert item.diff_type is DiffType.ALIAS_DIFF
        assert item.severity is Severity.HIGH

    def test_extra_field_rejected(self) -> None:
        with pytest.raises(ValidationError):
            TicketItem(unknown_field="surprise")


# ---------------------------------------------------------------------------
# Ticket
# ---------------------------------------------------------------------------


def _ticket_dict(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "ticket_id": "T-r-2026-08-27-001-abc123",
        "run_id": "r-2026-08-27-001",
        "case_id": "DA20260000001",
        "department": "呼吸内科",
        "owner_doctor_id": "D100245",
        "items": [
            {
                "subsystem": "emr_case首页",
                "field": "出院主诊断ICD10",
                "actual": "Z0000",
                "expected": "Z00.00",
                "diff_type": "口径差",
                "rule_id": "首页-口径差-出院主诊断ICD10",
                "severity": "high",
            }
        ],
        "status": "confirmed",
        "created_at": "2026-08-27T10:33:00+00:00",
        "confirmed_by": "D100245",
        "confirmed_at": "2026-08-27T10:35:00+00:00",
    }
    base.update(overrides)
    return base


class TestTicket:
    def test_minimal_construct_ok(self) -> None:
        t = Ticket(
            ticket_id="T-r-001-001",
            run_id="r-001",
            case_id="DA20260000001",
        )
        assert t.ticket_id == "T-r-001-001"
        assert t.status is TicketStatus.PENDING
        assert t.items == []
        assert t.department == ""
        assert t.owner_doctor_id == ""
        assert t.confirmed_by is None
        assert t.confirmed_at is None
        assert t.rejected_by is None
        assert t.written_back_by is None

    def test_full_construct(self) -> None:
        t = Ticket(**_ticket_dict())
        assert t.status is TicketStatus.CONFIRMED
        assert t.confirmed_by == "D100245"
        assert len(t.items) == 1
        assert t.items[0].diff_type is DiffType.ALIAS_DIFF

    def test_all_four_statuses(self) -> None:
        for s in TicketStatus:
            t = Ticket(
                ticket_id="T-001",
                run_id="r-001",
                case_id="DA001",
                status=s.value,
            )
            assert t.status is s

    def test_missing_ticket_id_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Ticket(run_id="r-001", case_id="DA001")  # type: ignore[call-arg]

    def test_missing_run_id_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Ticket(ticket_id="T-001", case_id="DA001")  # type: ignore[call-arg]

    def test_missing_case_id_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Ticket(ticket_id="T-001", run_id="r-001")  # type: ignore[call-arg]

    def test_invalid_status_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Ticket(
                ticket_id="T-001",
                run_id="r-001",
                case_id="DA001",
                status="pending_invalid",
            )

    def test_json_round_trip(self) -> None:
        t = Ticket(**_ticket_dict())
        s = t.model_dump_json()
        restored = Ticket.model_validate_json(s)
        assert restored == t

    def test_extra_field_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Ticket(**_ticket_dict(unknown_field="surprise"))

    def test_compatible_with_confirm_ticket_payload(self) -> None:
        """Ticket 应能直接校验 api/routers/tickets.py::confirm_ticket 写入的 dict"""
        router_payload: Dict[str, Any] = {
            "ticket_id": "T-r-001-001",
            "run_id": "r-001",
            "case_id": "DA20260000001",
            "department": "呼吸内科",
            "owner_doctor_id": "D100245",
            "items": [
                {
                    "subsystem": "emr_case首页",
                    "field": "出院主诊断ICD10",
                    "actual": "Z0000",
                    "expected": "Z00.00",
                    "diff_type": "口径差",
                    "rule_id": "首页-口径差-出院主诊断ICD10",
                    "severity": "high",
                }
            ],
            "status": "confirmed",
            "created_at": "2026-08-27T10:33:00+00:00",
            "confirmed_by": "D100245",
            "confirmed_at": "2026-08-27T10:35:00+00:00",
        }
        t = Ticket.model_validate(router_payload)
        assert t.status is TicketStatus.CONFIRMED
        assert t.items[0].diff_type is DiffType.ALIAS_DIFF


# ---------------------------------------------------------------------------
# JSON Schema 导出
# ---------------------------------------------------------------------------


class TestJsonSchemaExport:
    def test_hit_event_json_schema_has_required_fields(self) -> None:
        schema = HitEvent.model_json_schema()
        required = set(schema.get("required", []))
        # 11 个必含字段（spec §2.2）
        assert required == {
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

    def test_ticket_json_schema_has_required_fields(self) -> None:
        schema = Ticket.model_json_schema()
        required = set(schema.get("required", []))
        # 3 个必填：ticket_id / run_id / case_id
        assert required == {"ticket_id", "run_id", "case_id"}

    def test_run_config_json_schema_requires_subsystems_and_ids(self) -> None:
        schema = RunConfig.model_json_schema()
        required = set(schema.get("required", []))
        assert "subsystems" in required
        assert "ids" in required

    def test_diff_type_enum_in_schema(self) -> None:
        """JSON Schema 的 diff_type 应枚举 5 个值，便于 WebUI 自动生成下拉"""
        schema = HitEvent.model_json_schema()
        diff_type_schema = schema["properties"]["diff_type"]

        # Pydantic v2 可能用 $ref/$defs / anyOf/enum 多种形式输出；
        # 兼容 3 种写法：直接 enum / anyOf / $defs + $ref
        values: set = set()
        if "enum" in diff_type_schema:
            values.update(diff_type_schema["enum"])
        for sub in diff_type_schema.get("anyOf", []):
            if "enum" in sub:
                values.update(sub["enum"])
        if "$ref" in diff_type_schema:
            ref_key = diff_type_schema["$ref"].rsplit("/", 1)[-1]
            ref_def = schema.get("$defs", {}).get(ref_key, {})
            if "enum" in ref_def:
                values.update(ref_def["enum"])
        assert values == {
            "缺项",
            "口径差",
            "时间序冲突",
            "签字缺失",
            "版本不一致",
        }, f"got values={values!r}"


# ---------------------------------------------------------------------------
# 与现有模块的集成（最小集成测试）
# ---------------------------------------------------------------------------


class TestIntegration:
    """schema 与现有 dict-style 模块的兼容性 / 一致性"""

    def test_audit_action_enum_values_unchanged(self) -> None:
        """AuditAction 枚举值与 audit.py 完全一致（避免破坏既有 audit.log）"""
        assert {a.value for a in AuditAction} == {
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

    def test_run_status_enum_values_unchanged(self) -> None:
        """RunStatus 枚举值与 state.py 完全一致"""
        from emr_field_ops.schemas import RunStatus as RunStatusSchema

        assert {s.value for s in RunStatusSchema} == {
            "pending",
            "running",
            "done",
            "partial_fail",
            "cancelled",
        }

    def test_ticket_status_enum_values_unchanged(self) -> None:
        """TicketStatus 枚举值与 state.py 完全一致"""
        assert {s.value for s in TicketStatus} == {
            "pending",
            "confirmed",
            "rejected",
            "written_back",
        }

    def test_subsystem_values_match_crawler_factory(self) -> None:
        """Subsystem 值集合 == CheckerFactory.CRAWLERS key 集合"""
        schema_values = set(Subsystem.values())
        factory_keys = set(CheckerFactory.available_subsystems())
        assert schema_values == factory_keys

    def test_hit_event_validates_emit_hit_dict(self) -> None:
        """用 base.AbstractChecker.emit_hit 真实构造 hit → HitEvent.model_validate 通过"""
        from emr_field_ops.checkers.case_header import CaseHeaderChecker

        with __import__("tempfile").TemporaryDirectory() as tmpdir:
            checker = CaseHeaderChecker(runs_dir=Path(tmpdir))
            hit_dict = checker.emit_hit(
                run_id="r-test",
                case_id="DA20260000001",
                field="出院主诊断ICD10",
                rule_id="首页-口径差-出院主诊断ICD10",
                actual="Z0000",
                expected="Z00.00",
                diff_type="口径差",
                severity="high",
                message="Z0000 与院内口径 Z00.00 不一致",
            )
            assert hit_dict is not None
            # 必须能被 HitEvent 校验通过
            hit = HitEvent.model_validate(hit_dict)
            assert hit.diff_type is DiffType.ALIAS_DIFF
            assert hit.severity is Severity.HIGH
