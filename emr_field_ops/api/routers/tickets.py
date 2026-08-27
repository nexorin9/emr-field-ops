"""emr_field_ops.api.routers.tickets — 整改工单状态推进 / 导出

路由（T8）：
  - POST /api/tickets/confirm   pending → confirmed（写 ticket.json + audit.log）
  - POST /api/tickets/reject    pending → rejected
  - POST /api/tickets/export    dump CSV + JSON 到 export_dir，返回下载链接

状态机：emr_field_ops.state.TicketStateMachine 白名单推进；
非法转移返回 422（spec §4 closure_dimensions「不允许越级」）。
"""

from __future__ import annotations

import csv
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request

from ...state import (
    InvalidTransition,
    TicketStateMachine,
    TicketStatus,
)
from ..audit_io import AuditAction, append_audit

router = APIRouter(prefix="/api/tickets", tags=["tickets"])


def _runs_dir(request: Request) -> Path:
    return Path(request.app.state.runs_dir)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tickets_dir(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id / "tickets"


def _ticket_path(runs_dir: Path, run_id: str, ticket_id: str) -> Path:
    return _tickets_dir(runs_dir, run_id) / f"{ticket_id}.json"


def _new_ticket_id(run_id: str) -> str:
    suffix = secrets.token_hex(3)
    return f"T-{run_id}-{suffix}"


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 工单草稿构造（从命中事件聚合）
# ---------------------------------------------------------------------------


def _aggregate_ticket_items(
    runs_dir: Path, run_id: str, case_id: str
) -> List[Dict[str, Any]]:
    """从 hits/*.jsonl 收集与指定 case_id 相关的命中事件，聚合为 ticket.items[]"""
    items: List[Dict[str, Any]] = []
    hits_dir = runs_dir / run_id / "hits"
    if not hits_dir.exists():
        return items
    for path in sorted(hits_dir.glob("*.jsonl")):
        try:
            with path.open("r", encoding="utf-8") as fp:
                for line in fp:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if rec.get("case_id") == case_id:
                        items.append(
                            {
                                "subsystem": rec.get("subsystem"),
                                "field": rec.get("field"),
                                "actual": rec.get("actual"),
                                "expected": rec.get("expected"),
                                "diff_type": rec.get("diff_type"),
                                "rule_id": rec.get("rule_id"),
                                "severity": rec.get("severity"),
                            }
                        )
        except OSError:
            continue
    return items


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@router.post("/confirm")
async def confirm_ticket(payload: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """确认工单：pending → confirmed

    Body：
      {
        "run_id": "r-...",
        "case_id": "DA...",       # 必填
        "department": "呼吸内科",  # 可选
        "owner_doctor_id": "D100245",  # 可选
        "ticket_id": "T-..."      # 可选；缺省时新建草稿
      }
    """
    runs_dir = _runs_dir(request)
    run_id = payload.get("run_id")
    case_id = payload.get("case_id")
    if not run_id or not case_id:
        raise HTTPException(status_code=422, detail="run_id 与 case_id 均为必填")

    ticket_id = payload.get("ticket_id")
    if ticket_id:
        # 已有工单 → 走状态机推进
        ticket_path = _ticket_path(runs_dir, run_id, ticket_id)
        ticket = _read_json(ticket_path)
        if not ticket:
            raise HTTPException(
                status_code=404,
                detail=f"工单不存在: ticket_id={ticket_id}",
            )
        frm = TicketStatus(ticket.get("status", "pending"))
        sm = TicketStateMachine()
        try:
            sm.transition(frm, TicketStatus.CONFIRMED)
        except InvalidTransition as exc:
            raise HTTPException(
                status_code=422,
                detail=f"工单状态非法转移: {exc}",
            )
        actor = payload.get("actor") or "unknown"
        ticket["status"] = TicketStatus.CONFIRMED.value
        ticket["confirmed_by"] = actor
        ticket["confirmed_at"] = _now_iso()
        _write_json(ticket_path, ticket)
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.CONFIRM_TICKET,
            actor=actor,
            payload={"ticket_id": ticket_id, "case_id": case_id},
            ticket_id=ticket_id,
        )
        return ticket

    # 新建工单草稿 → 直接写为 confirmed（spec §3 「DataExplorer → 主任确认 → 医务科台账」）
    items = _aggregate_ticket_items(runs_dir, run_id, case_id)
    ticket_id = _new_ticket_id(run_id)
    actor = payload.get("actor") or "unknown"
    ticket = {
        "ticket_id": ticket_id,
        "run_id": run_id,
        "case_id": case_id,
        "department": payload.get("department") or "",
        "owner_doctor_id": payload.get("owner_doctor_id") or "",
        "items": items,
        "status": TicketStatus.CONFIRMED.value,
        "created_at": _now_iso(),
        "confirmed_by": actor,
        "confirmed_at": _now_iso(),
    }
    _write_json(_ticket_path(runs_dir, run_id, ticket_id), ticket)
    append_audit(
        runs_dir=runs_dir,
        run_id=run_id,
        action=AuditAction.CONFIRM_TICKET,
        actor=actor,
        payload={
            "ticket_id": ticket_id,
            "case_id": case_id,
            "items_count": len(items),
        },
        ticket_id=ticket_id,
    )
    return ticket


@router.post("/reject")
async def reject_ticket(payload: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """驳回工单：pending → rejected

    Body：{"ticket_id": "T-...", "actor": "主任工号", "run_id": "r-..."}
    """
    runs_dir = _runs_dir(request)
    ticket_id = payload.get("ticket_id")
    run_id = payload.get("run_id")
    actor = payload.get("actor") or "unknown"
    if not ticket_id or not run_id:
        raise HTTPException(status_code=422, detail="ticket_id 与 run_id 均为必填")
    ticket_path = _ticket_path(runs_dir, run_id, ticket_id)
    ticket = _read_json(ticket_path)
    if not ticket:
        raise HTTPException(status_code=404, detail=f"工单不存在: ticket_id={ticket_id}")

    frm = TicketStatus(ticket.get("status", "pending"))
    sm = TicketStateMachine()
    try:
        sm.transition(frm, TicketStatus.REJECTED)
    except InvalidTransition as exc:
        raise HTTPException(
            status_code=422,
            detail=f"工单状态非法转移: {exc}",
        )
    ticket["status"] = TicketStatus.REJECTED.value
    ticket["rejected_by"] = actor
    ticket["rejected_at"] = _now_iso()
    _write_json(ticket_path, ticket)
    append_audit(
        runs_dir=runs_dir,
        run_id=run_id,
        action=AuditAction.REJECT_TICKET,
        actor=actor,
        payload={"ticket_id": ticket_id},
        ticket_id=ticket_id,
    )
    return ticket


@router.post("/export")
async def export_tickets(payload: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """导出工单（CSV + JSON 双格式）

    Body：{"run_id": "r-...", "format": "all" | "csv" | "json", "out": "<文件名>"}
    """
    runs_dir = _runs_dir(request)
    run_id = payload.get("run_id")
    if not run_id:
        raise HTTPException(status_code=422, detail="run_id 为必填")
    fmt = (payload.get("format") or "all").lower()
    out = payload.get("out") or f"tickets_{run_id}"

    tickets_dir = _tickets_dir(runs_dir, run_id)
    if not tickets_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"run 暂无工单: run_id={run_id}",
        )

    tickets: List[Dict[str, Any]] = []
    for path in sorted(tickets_dir.glob("*.json")):
        t = _read_json(path)
        if t:
            tickets.append(t)

    if not tickets:
        raise HTTPException(
            status_code=404,
            detail=f"run 暂无工单可导出: run_id={run_id}",
        )

    # 按 ticket_id 排序（与 T20 export_tickets CLI 行为一致）
    tickets.sort(key=lambda t: t.get("ticket_id", ""))

    exported: Dict[str, str] = {}
    if fmt in ("csv", "all"):
        csv_path = runs_dir / run_id / f"{out}.csv"
        _write_tickets_csv(csv_path, tickets)
        exported["csv"] = str(csv_path)
    if fmt in ("json", "all"):
        json_path = runs_dir / run_id / f"{out}.json"
        _write_json(json_path, {"run_id": run_id, "tickets": tickets})
        exported["json"] = str(json_path)

    actor = payload.get("actor") or "api"
    append_audit(
        runs_dir=runs_dir,
        run_id=run_id,
        action=AuditAction.EXPORT_TICKET,
        actor=actor,
        payload={"format": fmt, "count": len(tickets), "out": out},
    )

    return {
        "run_id": run_id,
        "count": len(tickets),
        "files": exported,
    }


def _write_tickets_csv(path: Path, tickets: List[Dict[str, Any]]) -> None:
    """写 CSV（UTF-8 BOM + 字段口径与 spec §2.3 对齐）"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "ticket_id",
        "run_id",
        "case_id",
        "department",
        "owner_doctor_id",
        "status",
        "confirmed_by",
        "confirmed_at",
        "items_count",
        "items_json",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames)
        writer.writeheader()
        for t in tickets:
            items = t.get("items") or []
            writer.writerow(
                {
                    "ticket_id": t.get("ticket_id", ""),
                    "run_id": t.get("run_id", ""),
                    "case_id": t.get("case_id", ""),
                    "department": t.get("department", ""),
                    "owner_doctor_id": t.get("owner_doctor_id", ""),
                    "status": t.get("status", ""),
                    "confirmed_by": t.get("confirmed_by", ""),
                    "confirmed_at": t.get("confirmed_at", ""),
                    "items_count": len(items),
                    "items_json": json.dumps(items, ensure_ascii=False),
                }
            )


__all__ = ["router"]
