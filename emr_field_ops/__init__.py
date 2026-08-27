"""电子病历现场作业系统（emr-field-ops）

按子系统（病案首页 / 知情同意 / 医嘱 / 护理）字典派发核对器，
把命中事件按确定性字段规则落到 runs/<run_id>/hits/*.jsonl，
主任在 WebUI 确认后整改工单一键回写医务科台账。

**不**自动写 EMR 病历；**不**调用任何写入型接口。
"""

from .audit import (  # noqa: F401  (re-export)
    AuditAction,
    AuditLogger,
    append_audit,
    count_audit_lines,
    create_audit_logger,
    read_audit_lines,
)
from .schemas import (  # noqa: F401  (re-export)
    AuditAction as AuditActionSchema,  # 别名避免与上面 audit 的同名 import 冲突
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

__version__ = "0.1.0"
__all__ = [
    "__version__",
    # audit
    "AuditAction",
    "AuditLogger",
    "append_audit",
    "count_audit_lines",
    "create_audit_logger",
    "read_audit_lines",
    # schemas (T26)
    "AuditActionSchema",
    "CheckType",
    "DiffType",
    "HitEvent",
    "LoginType",
    "RunConfig",
    "RunState",
    "Severity",
    "Subsystem",
    "Ticket",
    "TicketItem",
    "TicketStatus",
    "TimeWindow",
    "get_factory_alignment",
]
