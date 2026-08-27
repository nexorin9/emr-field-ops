"""emr_field_ops.schemas — Pydantic v2 数据模型（spec §2 数据格式收口）

本模块提供 4 类核心 schema + 7 个枚举，统一收口 spec.md §2 的数据格式与字段口径：

枚举（与工厂 / 字典 / 状态机对齐）：
  - Subsystem：4 个 EMR 子系统标识（与 CheckerFactory.CRAWLERS key 一致）
  - CheckType：巡检类型（detail / search / creator）
  - LoginType：登录方式（sso / account / qrcode）
  - DiffType：5 种命中差异类型（缺项 / 口径差 / 时间序冲突 / 签字缺失 / 版本不一致）
  - Severity：3 级严重程度（high / mid / low）
  - AuditAction / RunStatus / TicketStatus：分别 re-export audit / state 模块，
    保证全模块枚举值唯一来源

数据模型（spec §2.1–2.3 字段口径 + JSON Schema 导出）：
  - RunConfig：WebUI → 后端 巡检配置
  - RunState：runs/<run_id>/state.json 内容
  - HitEvent：核对器 → Terminal / DataExplorer 命中事件
  - TicketItem：工单内单条命中聚合
  - Ticket：整改工单（pending / confirmed / rejected / written_back）

设计要点（spec §4 closure_dimensions 落地）：
  - 所有枚举值与现有工厂 / 规则 / API router 严格对齐；
  - 字段命名 100% 复用 spec §2（snake_case 字段 + 4 种语言无关值）；
  - 兼容现有 dict-style 代码：HitEvent.model_validate(dict) / .model_dump() round-trip
    等价于 json.loads / json.dumps，便于后续 router 渐进迁移；
  - JSON Schema 导出（model_json_schema）便于 WebUI 自动生成表单与单元测试 fixture；
  - ai_role=none：不引入任何 LLM / embedding / model_call 字段。

历史 / 重构路径：
  - 本模块原计划从 T3 拆分，因 T26 才落地，期间所有 router / checker 仍按 dict 形态实现；
  - schema 仅作为「真源」约束 + 校验 + 文档入口，不强制替换 dict；
  - 后续 router / checker 可逐步 Pydantic 化（model_validate(dict) + .model_dump()）。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from .audit import AuditAction as _AuditAction
from .factory import CheckerFactory
from .state import RunStatus as _RunStatus
from .state import TicketStatus as _TicketStatus

# =============================================================================
# 枚举（与工厂 / 字典 / 状态机对齐）
# =============================================================================


class Subsystem(str, Enum):
    """EMR 子系统标识（与 CheckerFactory.CRAWLERS key 对齐，spec §2.1）"""

    CASE_HEADER = "emr_case首页"
    CONSENT = "emr_consent"
    ORDER = "emr_order"
    NURSING = "emr_nursing"

    @classmethod
    def values(cls) -> List[str]:
        """返回全部枚举值字符串列表（按 enum 定义顺序）"""
        return [s.value for s in cls]

    @classmethod
    def is_valid(cls, value: str) -> bool:
        """快速判断字符串是否为本枚举的合法值"""
        return value in cls.values()

    @classmethod
    def from_string(cls, value: str) -> "Subsystem":
        """字符串→枚举；非法时抛 ValueError（含可用列表）"""
        try:
            return cls(value)
        except ValueError as exc:
            raise ValueError(
                f"非法 subsystem={value!r}；可用 {cls.values()}"
            ) from exc


class CheckType(str, Enum):
    """巡检类型（spec §2.1 crawl_type）"""

    SEARCH = "search"
    DETAIL = "detail"
    CREATOR = "creator"


class LoginType(str, Enum):
    """登录方式（spec §2.1 login_type）"""

    SSO = "sso"
    ACCOUNT = "account"
    QRCODE = "qrcode"


class DiffType(str, Enum):
    """5 种命中差异类型（spec §2.2 / §3）"""

    MISSING = "缺项"
    ALIAS_DIFF = "口径差"
    SEQUENCE_CONFLICT = "时间序冲突"
    SIGNATURE_MISSING = "签字缺失"
    VERSION_MISMATCH = "版本不一致"


class Severity(str, Enum):
    """3 级严重程度（spec §2.2）"""

    HIGH = "high"
    MID = "mid"
    LOW = "low"


# ---- re-export 别名（spec §2 / §4 closure_dimensions）----

AuditAction = _AuditAction
"""审计动作枚举（audit.AuditAction 的 re-export）"""

RunStatus = _RunStatus
"""巡检 run 状态枚举（state.RunStatus 的 re-export）"""

TicketStatus = _TicketStatus
"""工单状态枚举（state.TicketStatus 的 re-export）"""


# =============================================================================
# 配置 / 状态
# =============================================================================


class TimeWindow(BaseModel):
    """巡检时间窗（spec §2.1）

    注：from / to 均为可选；不传表示不限时间窗。
    """

    model_config = ConfigDict(extra="forbid")

    from_: Optional[str] = Field(default=None, alias="from", description="起始日期 (ISO YYYY-MM-DD)")
    to: Optional[str] = Field(default=None, description="截止日期 (ISO YYYY-MM-DD)")


class RunConfig(BaseModel):
    """巡检配置（spec §2.1：WebUI → 后端）

    字段口径与 api/routers/check.py::_POST_START 严格对齐。
    """

    model_config = ConfigDict(extra="forbid")

    run_id: Optional[str] = Field(default=None, description="run_id；缺省时服务端生成")
    subsystems: List[Subsystem] = Field(
        ...,
        min_length=1,
        description="巡检子系统列表（至少 1 个）",
    )
    ids: List[str] = Field(
        ...,
        min_length=1,
        description="病案号 / 住院号 / 同意书号 / 工号（至少 1 个）",
    )
    time_window: TimeWindow = Field(
        default_factory=TimeWindow,
        description="巡检时间窗；空表示不限",
    )
    login_type: LoginType = Field(default=LoginType.SSO, description="登录方式")
    crawl_type: CheckType = Field(default=CheckType.SEARCH, description="巡检类型")
    keywords: List[str] = Field(default_factory=list, description="关键词列表")
    ruleset_version: str = Field(default="rs-v1", description="规则集版本")

    def to_legacy_dict(self) -> Dict[str, Any]:
        """转回 router 现有的 dict 形态（向后兼容）

        供 api/routers/check.py::_POST_START 渐进迁移；
        新代码建议直接用 model.model_dump(by_alias=True)。
        """
        return self.model_dump(by_alias=True, mode="json")


class RunState(BaseModel):
    """巡检 run 状态（runs/<run_id>/state.json 内容）

    字段口径与 api/routers/check.py::_POST_START state 初始化段 + 终态写回段对齐。
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(..., description="run_id（与 config.run_id 一致）")
    status: RunStatus = Field(default=RunStatus.PENDING, description="run 状态")
    subsystems: List[str] = Field(default_factory=list, description="已派发子系统列表")
    ids: List[str] = Field(default_factory=list, description="已派发 id 列表")
    total_cases: int = Field(default=0, ge=0, description="cases × subsystems 总数")
    started_at: Optional[str] = Field(default=None, description="起始时间 (ISO8601 UTC)")
    finished_at: Optional[str] = Field(default=None, description="结束时间 (ISO8601 UTC)")
    hits_total: int = Field(default=0, ge=0, description="命中事件总数")
    failed_subsystems: List[str] = Field(
        default_factory=list,
        description="跑失败 / 跳过 / 异常的 subsystem 列表",
    )


# =============================================================================
# 命中事件 / 工单
# =============================================================================


class HitEvent(BaseModel):
    """命中事件（spec §2.2：核对器 → Terminal / DataExplorer）

    字段口径与 emr_field_ops.checkers.base.AbstractChecker.emit_hit 严格对齐：
      - 11 个必含字段：run_id / ts / subsystem / case_id / field /
        actual / expected / diff_type / rule_id / severity
      - 1 个可选字段：message（emit_hit 在 message != None 时写入）
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(..., description="所属 run_id")
    ts: str = Field(..., description="事件时间 (ISO8601 UTC)")
    subsystem: str = Field(..., description="子系统（与 CheckerFactory.CRAWLERS key 对齐）")
    case_id: str = Field(..., description="病案号 / 住院号 / 同意书号 / 工号")
    field: str = Field(..., description="被命中的字段名（与 field_aliases.yaml 对齐）")
    actual: Any = Field(..., description="实际命中值")
    expected: Any = Field(..., description="期望值 / 口径基线")
    diff_type: DiffType = Field(..., description="5 种差异类型之一")
    rule_id: str = Field(..., description="规则 ID（与 field_aliases.yaml 一致）")
    severity: Severity = Field(..., description="3 级严重程度")
    message: Optional[str] = Field(default=None, description="可选人工可读判定依据")


class TicketItem(BaseModel):
    """工单内单条命中聚合（spec §2.3 items[]）

    字段口径与 api/routers/tickets.py::_aggregate_ticket_items 严格对齐；
    子系统字段冗余保留便于 DataExplorer 直接分组展示。
    """

    model_config = ConfigDict(extra="forbid")

    subsystem: Optional[str] = Field(default=None, description="所属子系统")
    field: Optional[str] = Field(default=None, description="字段名")
    actual: Any = Field(default=None, description="实际命中值")
    expected: Any = Field(default=None, description="期望值")
    diff_type: Optional[DiffType] = Field(default=None, description="差异类型")
    rule_id: Optional[str] = Field(default=None, description="规则 ID")
    severity: Optional[Severity] = Field(default=None, description="严重程度")


class Ticket(BaseModel):
    """整改工单（spec §2.3：DataExplorer → 主任确认 → 医务科台账）

    字段口径与 api/routers/tickets.py::confirm_ticket / reject_ticket 严格对齐：
      - 创建时由 /confirm 直接置 status=CONFIRMED（spec §3 工作闭环）；
      - /reject 置 status=REJECTED + rejected_by / rejected_at；
      - 未来 /write_back 置 status=WRITTEN_BACK + written_back_by / written_back_at。
    """

    model_config = ConfigDict(extra="forbid")

    ticket_id: str = Field(..., description="工单 ID（T-<run_id>-<6 hex>）")
    run_id: str = Field(..., description="所属 run_id")
    case_id: str = Field(..., description="病案号")
    department: str = Field(default="", description="科室（医务科手工分派）")
    owner_doctor_id: str = Field(default="", description="主诊医师工号")
    items: List[TicketItem] = Field(default_factory=list, description="聚合的命中事件列表")
    status: TicketStatus = Field(default=TicketStatus.PENDING, description="工单状态")
    created_at: Optional[str] = Field(default=None, description="创建时间 (ISO8601 UTC)")
    confirmed_by: Optional[str] = Field(default=None, description="确认者（主任工号）")
    confirmed_at: Optional[str] = Field(default=None, description="确认时间 (ISO8601 UTC)")
    rejected_by: Optional[str] = Field(default=None, description="驳回者")
    rejected_at: Optional[str] = Field(default=None, description="驳回时间 (ISO8601 UTC)")
    written_back_by: Optional[str] = Field(default=None, description="回写者")
    written_back_at: Optional[str] = Field(default=None, description="回写时间 (ISO8601 UTC)")


# =============================================================================
# 公共工具
# =============================================================================


def get_factory_alignment() -> Dict[str, Any]:
    """返回 schema Subsystem 与 CheckerFactory 的对齐校验报告

    Returns:
        dict 含 schema_values / factory_keys / aligned (bool) / missing_in_factory /
        missing_in_schema，便于 Round 收尾 / CI 守住 schema 与工厂一致。
    """
    schema_values = Subsystem.values()
    factory_keys = CheckerFactory.available_subsystems()
    aligned = set(schema_values) == set(factory_keys)
    return {
        "schema_values": sorted(schema_values),
        "factory_keys": sorted(factory_keys),
        "aligned": aligned,
        "missing_in_factory": sorted(set(schema_values) - set(factory_keys)),
        "missing_in_schema": sorted(set(factory_keys) - set(schema_values)),
    }


__all__ = [
    # 枚举
    "Subsystem",
    "CheckType",
    "LoginType",
    "DiffType",
    "Severity",
    "AuditAction",
    "RunStatus",
    "TicketStatus",
    # 数据模型
    "TimeWindow",
    "RunConfig",
    "RunState",
    "HitEvent",
    "TicketItem",
    "Ticket",
    # 工具
    "get_factory_alignment",
]
