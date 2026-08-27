"""tests.test_state_machine — run / ticket 状态机白名单推进测试

覆盖：
- Run 合法转移（pending→running、running→done、running→partial_fail、running→cancelled、pending→cancelled）
- Run 非法转移（done→running、cancelled→running、自循环、跨级）
- Ticket 合法转移（pending→confirmed、pending→rejected、confirmed→written_back）
- Ticket 非法转移（pending→written_back 跨级、confirmed→rejected、rejected→任何、自循环）
- InvalidTransition 异常属性（entity / frm / to / allowed）
- is_terminal 判定
"""

from __future__ import annotations

import pytest

from emr_field_ops.state import (
    InvalidTransition,
    RunStateMachine,
    RunStatus,
    TicketStateMachine,
    TicketStatus,
)


# ---------------------------------------------------------------------------
# Run 状态机
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "frm,to",
    [
        (RunStatus.PENDING, RunStatus.RUNNING),
        (RunStatus.PENDING, RunStatus.CANCELLED),
        (RunStatus.RUNNING, RunStatus.DONE),
        (RunStatus.RUNNING, RunStatus.PARTIAL_FAIL),
        (RunStatus.RUNNING, RunStatus.CANCELLED),
    ],
)
def test_run_legal_transitions(frm, to):
    """Run 合法转移：白名单内不应抛异常"""
    sm = RunStateMachine()
    sm.transition(frm, to)  # 不抛即通过


@pytest.mark.parametrize(
    "frm,to",
    [
        # 终态不能再转
        (RunStatus.DONE, RunStatus.RUNNING),
        (RunStatus.PARTIAL_FAIL, RunStatus.RUNNING),
        (RunStatus.CANCELLED, RunStatus.RUNNING),
        # 自循环
        (RunStatus.PENDING, RunStatus.PENDING),
        (RunStatus.RUNNING, RunStatus.RUNNING),
        # 跨级：pending → done（必须经过 running）
        (RunStatus.PENDING, RunStatus.DONE),
        (RunStatus.PENDING, RunStatus.PARTIAL_FAIL),
        # 反向
        (RunStatus.RUNNING, RunStatus.PENDING),
    ],
)
def test_run_illegal_transitions_raise(frm, to):
    """Run 非法转移：抛 InvalidTransition"""
    sm = RunStateMachine()
    with pytest.raises(InvalidTransition) as exc_info:
        sm.transition(frm, to)
    assert exc_info.value.entity == "run"
    assert exc_info.value.frm == frm.value
    assert exc_info.value.to == to.value
    # allowed 是合法的目标状态集合（不含 frm，也不含 to）
    assert to not in exc_info.value.allowed
    # allowed 应只含 RunStatus 的合法 enum 值（字符串）
    for s in exc_info.value.allowed:
        assert s in {rs.value for rs in RunStatus}


def test_run_invalid_transition_exception_attributes():
    """InvalidTransition 异常暴露 entity / frm / to / allowed"""
    sm = RunStateMachine()
    with pytest.raises(InvalidTransition) as exc_info:
        sm.transition(RunStatus.DONE, RunStatus.RUNNING)
    err = exc_info.value
    assert err.entity == "run"
    assert err.frm == "done"
    assert err.to == "running"
    assert err.allowed == frozenset()  # 终态无允许目标


def test_run_terminal_states():
    """done / partial_fail / cancelled 是终态；pending / running 不是"""
    assert RunStateMachine.is_terminal(RunStatus.DONE) is True
    assert RunStateMachine.is_terminal(RunStatus.PARTIAL_FAIL) is True
    assert RunStateMachine.is_terminal(RunStatus.CANCELLED) is True
    assert RunStateMachine.is_terminal(RunStatus.PENDING) is False
    assert RunStateMachine.is_terminal(RunStatus.RUNNING) is False


def test_run_allowed_targets():
    """allowed_targets 返回正确集合"""
    assert RunStateMachine.allowed_targets(RunStatus.PENDING) == frozenset(
        {RunStatus.RUNNING, RunStatus.CANCELLED}
    )
    assert RunStateMachine.allowed_targets(RunStatus.RUNNING) == frozenset(
        {RunStatus.DONE, RunStatus.PARTIAL_FAIL, RunStatus.CANCELLED}
    )
    assert RunStateMachine.allowed_targets(RunStatus.DONE) == frozenset()


# ---------------------------------------------------------------------------
# Ticket 状态机
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "frm,to",
    [
        (TicketStatus.PENDING, TicketStatus.CONFIRMED),
        (TicketStatus.PENDING, TicketStatus.REJECTED),
        (TicketStatus.CONFIRMED, TicketStatus.WRITTEN_BACK),
    ],
)
def test_ticket_legal_transitions(frm, to):
    """Ticket 合法转移"""
    sm = TicketStateMachine()
    sm.transition(frm, to)


@pytest.mark.parametrize(
    "frm,to",
    [
        # 跨级：pending → written_back（必须经过 confirmed）
        (TicketStatus.PENDING, TicketStatus.WRITTEN_BACK),
        # confirmed 不允许直接转 rejected
        (TicketStatus.CONFIRMED, TicketStatus.REJECTED),
        # 反向
        (TicketStatus.CONFIRMED, TicketStatus.PENDING),
        (TicketStatus.REJECTED, TicketStatus.PENDING),
        (TicketStatus.REJECTED, TicketStatus.CONFIRMED),
        # 终态再转
        (TicketStatus.WRITTEN_BACK, TicketStatus.CONFIRMED),
        (TicketStatus.WRITTEN_BACK, TicketStatus.REJECTED),
        # 自循环
        (TicketStatus.PENDING, TicketStatus.PENDING),
        (TicketStatus.CONFIRMED, TicketStatus.CONFIRMED),
    ],
)
def test_ticket_illegal_transitions_raise(frm, to):
    """Ticket 非法转移"""
    sm = TicketStateMachine()
    with pytest.raises(InvalidTransition) as exc_info:
        sm.transition(frm, to)
    assert exc_info.value.entity == "ticket"
    assert exc_info.value.frm == frm.value
    assert exc_info.value.to == to.value


def test_ticket_terminal_states():
    """rejected / written_back 是终态；pending / confirmed 不是"""
    assert TicketStateMachine.is_terminal(TicketStatus.REJECTED) is True
    assert TicketStateMachine.is_terminal(TicketStatus.WRITTEN_BACK) is True
    assert TicketStateMachine.is_terminal(TicketStatus.PENDING) is False
    assert TicketStateMachine.is_terminal(TicketStatus.CONFIRMED) is False


def test_ticket_allowed_targets():
    """Ticket allowed_targets 正确"""
    assert TicketStateMachine.allowed_targets(TicketStatus.PENDING) == frozenset(
        {TicketStatus.CONFIRMED, TicketStatus.REJECTED}
    )
    assert TicketStateMachine.allowed_targets(TicketStatus.CONFIRMED) == frozenset(
        {TicketStatus.WRITTEN_BACK}
    )
    assert TicketStateMachine.allowed_targets(TicketStatus.REJECTED) == frozenset()


# ---------------------------------------------------------------------------
# 状态机实体独立性
# ---------------------------------------------------------------------------


def test_run_and_ticket_are_independent():
    """Run 和 Ticket 状态机独立（不应共享 transition 表）"""
    # run 允许 pending → cancelled
    RunStateMachine().transition(RunStatus.PENDING, RunStatus.CANCELLED)
    # 但 ticket 不允许 cancelled（那是 run 的概念）：ticket 的 allowed_targets 集合不含 cancelled
    ticket_allowed = TicketStateMachine.allowed_targets(TicketStatus.PENDING)
    assert "cancelled" not in ticket_allowed
    assert ticket_allowed == frozenset({"confirmed", "rejected"})
    # 反之：run 的 allowed_targets 集合不含 confirmed / written_back（ticket 概念）
    run_allowed = RunStateMachine.allowed_targets(RunStatus.PENDING)
    assert "confirmed" not in run_allowed
    assert "written_back" not in run_allowed
