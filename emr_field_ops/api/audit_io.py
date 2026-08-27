"""emr_field_ops.api.audit_io — 路由器层审计日志 I/O（向后兼容 shim）

T13 阶段：本模块将实现统一上移到 `emr_field_ops.audit.AuditLogger`。
为保证 T8 routers（routers/check.py + routers/tickets.py）继续可用，
本文件 re-export 顶层模块的全部公开 API：

    from emr_field_ops.audit import (
        AuditAction,
        AuditLogger,
        append_audit,
        create_audit_logger,
        count_audit_lines,
        read_audit_lines,
    )

后续 routers 也可直接 import 顶层 `emr_field_ops.audit`；本 shim 保留至
下一轮自然淘汰。
"""

from __future__ import annotations

from ..audit import (  # noqa: F401  (re-export)
    AuditAction,
    AuditLogger,
    append_audit,
    count_audit_lines,
    create_audit_logger,
    read_audit_lines,
)


__all__ = [
    "AuditAction",
    "AuditLogger",
    "append_audit",
    "count_audit_lines",
    "create_audit_logger",
    "read_audit_lines",
]