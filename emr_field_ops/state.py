"""emr_field_ops.state — run / 工单状态机

巡检 run 状态机：
    pending → running → done | partial_fail | cancelled
    （pending 可被取消；running 可自然完成 / 部分失败 / 主动取消）

工单状态机：
    pending → confirmed → written_back
    pending → rejected
    （rejected 是终态；confirmed 必须显式写回，不允许跳过 written_back 直接完成）

状态由后端状态机推进（spec.md §4 状态生命周期），不允许越级；
所有非法转移抛 InvalidTransition，由 API 层映射为 422。
"""

from __future__ import annotations

from enum import Enum
from typing import Dict, FrozenSet


class InvalidTransition(Exception):
    """状态机非法转移异常

    Args:
        entity: "run" 或 "ticket"
        frm: 当前状态
        to: 试图转移到的状态
        allowed: 当前状态下所有允许的目标状态
    """

    def __init__(self, entity: str, frm: str, to: str, allowed: FrozenSet[str]) -> None:
        self.entity = entity
        self.frm = frm
        self.to = to
        self.allowed = allowed
        super().__init__(
            f"{entity} 状态非法转移: {frm!r} -> {to!r}; "
            f"{frm!r} 仅允许转移到 {sorted(allowed)!r}"
        )


# ---------------------------------------------------------------------------
# Run 状态机
# ---------------------------------------------------------------------------


class RunStatus(str, Enum):
    """巡检 run 状态（4 态）"""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    PARTIAL_FAIL = "partial_fail"
    CANCELLED = "cancelled"


# Run 白名单：from_state -> {allowed to_states}
_RUN_TRANSITIONS: Dict[RunStatus, FrozenSet[RunStatus]] = {
    RunStatus.PENDING: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset(
        {RunStatus.DONE, RunStatus.PARTIAL_FAIL, RunStatus.CANCELLED}
    ),
    # 终态：done / partial_fail / cancelled 不再转移
    RunStatus.DONE: frozenset(),
    RunStatus.PARTIAL_FAIL: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


class RunStateMachine:
    """巡检 run 状态机（白名单推进）

    用法：
        sm = RunStateMachine()
        sm.transition(RunStatus.PENDING, RunStatus.RUNNING)
        sm.transition(RunStatus.RUNNING, RunStatus.DONE)
    """

    entity = "run"

    def transition(self, frm: RunStatus, to: RunStatus) -> None:
        """推进 run 状态

        Raises:
            InvalidTransition: 目标状态不在当前状态的允许集合中
        """
        allowed = _RUN_TRANSITIONS[frm]
        if to not in allowed:
            raise InvalidTransition(self.entity, frm.value, to.value, frozenset(s.value for s in allowed))

    @classmethod
    def allowed_targets(cls, frm: RunStatus) -> FrozenSet[RunStatus]:
        """返回当前状态下所有允许的目标状态"""
        return _RUN_TRANSITIONS[frm]

    @classmethod
    def is_terminal(cls, status: RunStatus) -> bool:
        """是否终态（done / partial_fail / cancelled）"""
        return len(_RUN_TRANSITIONS[status]) == 0


# ---------------------------------------------------------------------------
# Ticket 状态机
# ---------------------------------------------------------------------------


class TicketStatus(str, Enum):
    """整改工单状态（4 态）"""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    WRITTEN_BACK = "written_back"


# Ticket 白名单：
#   pending → confirmed | rejected
#   confirmed → written_back（不允许跳到 rejected，也不允许跳过 written_back）
#   rejected / written_back 终态
_TICKET_TRANSITIONS: Dict[TicketStatus, FrozenSet[TicketStatus]] = {
    TicketStatus.PENDING: frozenset({TicketStatus.CONFIRMED, TicketStatus.REJECTED}),
    TicketStatus.CONFIRMED: frozenset({TicketStatus.WRITTEN_BACK}),
    TicketStatus.REJECTED: frozenset(),
    TicketStatus.WRITTEN_BACK: frozenset(),
}


class TicketStateMachine:
    """整改工单状态机（白名单推进）

    用法：
        sm = TicketStateMachine()
        sm.transition(TicketStatus.PENDING, TicketStatus.CONFIRMED)
        sm.transition(TicketStatus.CONFIRMED, TicketStatus.WRITTEN_BACK)
    """

    entity = "ticket"

    def transition(self, frm: TicketStatus, to: TicketStatus) -> None:
        """推进工单状态

        Raises:
            InvalidTransition: 目标状态不在当前状态的允许集合中
        """
        allowed = _TICKET_TRANSITIONS[frm]
        if to not in allowed:
            raise InvalidTransition(self.entity, frm.value, to.value, frozenset(s.value for s in allowed))

    @classmethod
    def allowed_targets(cls, frm: TicketStatus) -> FrozenSet[TicketStatus]:
        return _TICKET_TRANSITIONS[frm]

    @classmethod
    def is_terminal(cls, status: TicketStatus) -> bool:
        return len(_TICKET_TRANSITIONS[status]) == 0


__all__ = [
    "InvalidTransition",
    "RunStatus",
    "RunStateMachine",
    "TicketStatus",
    "TicketStateMachine",
]
