"""emr_field_ops.audit — 统一审计日志（append-only JSONL + AuditLogger 类）

T13 落地（spec §4 closure_dimensions「安全审计」）：
  - 单一入口：`AuditLogger` 类 + `append_audit()` 模块便捷函数
  - 路径：`runs/<run_id>/audit.log`，每行一条 JSON 记录
  - 字段口径（spec §2）：
      ts（ISO8601 UTC） / actor / action / run_id / payload_hash [/ payload] [/ ticket_id]
  - payload_hash = `sha256:` + sha256(json.dumps(payload, sort_keys=True))
  - 并发安全：模块级 `threading.Lock` 保护行写入不交错
  - 兼容：T8 routers 仍可从 `emr_field_ops.api.audit_io` 引用本模块（向后兼容 shim）

后续调用点（T20 export_tickets / T21 compare_baseline / T22 测试 / T26 schemas
/ T31 run_summary / T32 alias_table_validate）统一 `from emr_field_ops.audit
import AuditLogger, AuditAction, append_audit, create_audit_logger`。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Union


class AuditAction(str, Enum):
    """审计动作枚举（spec §2 / §4 closure_dimensions「安全审计」）

    新增动作在枚举末尾追加；不要重新排序既有值（避免破坏既有 audit.log
    历史记录的稳定性）。
    """

    START_CHECK = "START_CHECK"
    STOP_CHECK = "STOP_CHECK"
    CONFIRM_TICKET = "CONFIRM_TICKET"
    REJECT_TICKET = "REJECT_TICKET"
    EXPORT_TICKET = "EXPORT_TICKET"
    FETCH_CASE = "FETCH_CASE"
    COMPARE_BASELINE = "COMPARE_BASELINE"
    RUN_SUMMARY = "RUN_SUMMARY"
    ALIAS_TABLE_VALIDATE = "ALIAS_TABLE_VALIDATE"


# 模块级写锁：进程内并发写 audit.log 行不交错（spec §4「并发写无丢失」）。
# 注：用模块级单例锁即可，因为 AuditLogger 在同一进程内都写同一个 audit.log；
# 若未来需要多线程隔离，可改成 AuditLogger 实例级锁（当前实现保留模块级锁
# 以保证测试断言 count_lines() 与并发 append 之间的一致性）。
_LOCK = threading.Lock()


def _hash_payload(payload: Any) -> str:
    """计算 payload 的 sha256（用于审计防篡改回溯）

    Args:
        payload: 任意可 JSON 序列化的字典；None 视为空字符串

    Returns:
        "sha256:<64 hex>" 字符串
    """
    if payload is None:
        raw = ""
    else:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    """当前 UTC 时间，秒精度（ISO 8601）"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AuditLogger:
    """Append-only 审计日志写入器

    使用模式：

        logger = AuditLogger(runs_dir="/var/emr/runs", run_id="r-2026-08-27-001")
        record = logger.append(
            action=AuditAction.START_CHECK,
            actor="api",
            payload={"subsystems": ["emr_case首页"], "ids": ["DA20260800123"]},
        )
        # record = {"ts": "2026-08-27T10:32:11+00:00", "actor": "api", ...}

    写入路径：`runs/<run_id>/audit.log`（自动 mkdir parents）。
    并发安全：模块级 `_LOCK` 保护同一进程内并发写不交错。
    """

    def __init__(
        self,
        runs_dir: Union[str, os.PathLike[str]],
        run_id: str,
    ) -> None:
        self.runs_dir = Path(runs_dir)
        self.run_id = run_id

    # ----- 路径派生 -----

    @property
    def log_path(self) -> Path:
        """audit.log 完整路径（`runs/<run_id>/audit.log`）"""
        return self.runs_dir / self.run_id / "audit.log"

    # ----- 写入 -----

    def append(
        self,
        *,
        action: Union[AuditAction, str],
        actor: str,
        payload: Optional[Dict[str, Any]] = None,
        ticket_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """追加一条审计记录到 audit.log

        Args:
            action: AuditAction 或其字符串值
            actor: 操作者（"api" / 主任工号 / "system" / "cli" 等）
            payload: 任意可 JSON 序列化的字典（默认 None 表示不存 payload）
            ticket_id: 与工单相关时填（默认 None）

        Returns:
            写入的 record 字典（便于测试断言 + 调用方再加工）

        Raises:
            TypeError: actor 不是非空字符串
        """
        if not isinstance(actor, str) or not actor:
            raise TypeError(
                f"actor must be a non-empty string, got {actor!r}"
            )
        action_str = (
            action.value if isinstance(action, AuditAction) else str(action)
        )
        record: Dict[str, Any] = {
            "ts": _now_iso(),
            "actor": actor,
            "action": action_str,
            "run_id": self.run_id,
            "payload_hash": _hash_payload(payload),
        }
        # 仅当 payload 非 None 时写入；None 视作「无 payload 字段」
        if payload is not None:
            record["payload"] = payload
        if ticket_id is not None:
            record["ticket_id"] = ticket_id

        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with _LOCK:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fp:
                fp.write(line + "\n")
        return record

    # ----- 读取 / 计数（便于测试与回溯） -----

    def count_lines(self) -> int:
        """返回 audit.log 当前行数（非空行）"""
        return count_audit_lines(self.runs_dir, self.run_id)

    def read_lines(self) -> List[Dict[str, Any]]:
        """读取 audit.log 全部行（按时间序）"""
        return read_audit_lines(self.runs_dir, self.run_id)


def create_audit_logger(
    runs_dir: Union[str, os.PathLike[str]],
    run_id: str,
) -> AuditLogger:
    """工厂方法：创建 AuditLogger 实例

    单一入口；后续 T20 export_tickets / T21 compare_baseline / T31 run_summary
    / T32 alias_table_validate 等 CLI 均通过此工厂拿 logger，便于未来替换
    实现（如换成 logging.handlers.WatchedFileHandler）。
    """
    return AuditLogger(runs_dir=runs_dir, run_id=run_id)


def append_audit(
    *,
    runs_dir: Union[str, os.PathLike[str]],
    run_id: str,
    action: Union[AuditAction, str],
    actor: str,
    payload: Optional[Dict[str, Any]] = None,
    ticket_id: Optional[str] = None,
) -> Dict[str, Any]:
    """便捷函数：直接追加一行审计（内部委托 AuditLogger）

    用法：
        append_audit(
            runs_dir=RUNS_DIR,
            run_id=run_id,
            action=AuditAction.CONFIRM_TICKET,
            actor="director-D100245",
            payload={"ticket_id": "T-r-001-001"},
            ticket_id="T-r-001-001",
        )
    """
    logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
    return logger.append(
        action=action,
        actor=actor,
        payload=payload,
        ticket_id=ticket_id,
    )


def count_audit_lines(
    runs_dir: Union[str, os.PathLike[str]],
    run_id: str,
) -> int:
    """便捷函数：返回 audit.log 当前行数（不存在则 0）"""
    path = Path(runs_dir) / run_id / "audit.log"
    if not path.exists():
        return 0
    with path.open("r", encoding="utf-8") as fp:
        return sum(1 for _ in fp if _.strip())


def read_audit_lines(
    runs_dir: Union[str, os.PathLike[str]],
    run_id: str,
) -> List[Dict[str, Any]]:
    """便捷函数：读取 audit.log 全部行（按时间序）"""
    path = Path(runs_dir) / run_id / "audit.log"
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            out.append(json.loads(line))
    return out


__all__ = [
    "AuditAction",
    "AuditLogger",
    "append_audit",
    "create_audit_logger",
    "count_audit_lines",
    "read_audit_lines",
]