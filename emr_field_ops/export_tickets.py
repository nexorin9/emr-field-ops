"""emr_field_ops.export_tickets — 整改工单导出 CLI（T20）

CLI 入口（spec §3 工作闭环「结果进入医务科台账」）：

    python -m emr_field_ops.export_tickets <run_id> --out tickets.csv --format csv|json|all

- 遍历 ``runs/<run_id>/tickets/*.json`` → 按 ``ticket_id`` 排序；
- 输出 **CSV（UTF-8 BOM）** + **JSON** 双格式，便于医务科直接 Excel 打开
  + 程序读取；
- 调 ``AuditLogger.append(action=AuditAction.EXPORT_TICKET, ...)`` 写入
  ``runs/<run_id>/audit.log`` 一行审计，含 ``payload_hash``；
- 字段口径与 spec §2.3 一致（``ticket_id / run_id / case_id / department
  / owner_doctor_id / status / confirmed_by / confirmed_at``），items[] 序列
  化为 ``items_count`` 与 ``items_json`` 两列。

字段口径复用 T8 ``api/routers/tickets.py::_write_tickets_csv``，与 WebUI
``/api/tickets/export`` 端点输出完全一致（CSV 列序、UTF-8 BOM、JSON 包装）。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

from .audit import AuditAction, create_audit_logger


# CSV 字段顺序（spec §2.3 Ticket 字段 + T8 端点 CSV 输出口径一致）
CSV_FIELDS: List[str] = [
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

# 默认输出文件名（无 --out 时使用）
DEFAULT_OUT_BASENAME = "tickets"


# ---------------------------------------------------------------------------
# 工具函数（便于测试桩掉）
# ---------------------------------------------------------------------------


def _tickets_dir(runs_dir: Path, run_id: str) -> Path:
    """``runs/<run_id>/tickets/`` 路径派生"""
    return runs_dir / run_id / "tickets"


def _read_tickets(runs_dir: Path, run_id: str) -> List[Dict[str, Any]]:
    """读取 ``runs/<run_id>/tickets/*.json`` 全部工单，按 ticket_id 排序

    行为：
      - tickets 目录不存在 → 返回空列表（CLI 端抛 NotFoundError 给上层捕获）
      - JSON 解析失败的 ticket 跳过（不影响其它工单导出，便于部分损坏恢复）
      - 工单无 ``ticket_id`` 字段 → 排在最前（空串字典序最小）
    """
    tickets_dir = _tickets_dir(runs_dir, run_id)
    if not tickets_dir.exists():
        return []

    tickets: List[Dict[str, Any]] = []
    for path in sorted(tickets_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            tickets.append(data)

    tickets.sort(key=lambda t: t.get("ticket_id", "") or "")
    return tickets


def _write_tickets_csv(path: Path, tickets: List[Dict[str, Any]]) -> int:
    """写 CSV（UTF-8 BOM + spec §2.3 字段口径）

    Returns:
        写入的行数（含 header 行）
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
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
                    "confirmed_by": t.get("confirmed_by", "") or "",
                    "confirmed_at": t.get("confirmed_at", "") or "",
                    "items_count": len(items) if isinstance(items, list) else 0,
                    "items_json": json.dumps(items, ensure_ascii=False)
                    if isinstance(items, list)
                    else "[]",
                }
            )
    # header + 1 行/ticket
    return 1 + len(tickets)


def _write_tickets_json(
    path: Path, run_id: str, tickets: List[Dict[str, Any]]
) -> None:
    """写 JSON（顶层 {run_id, tickets[]}）"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": run_id,
        "exported_at": _now_iso(),
        "count": len(tickets),
        "tickets": tickets,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _now_iso() -> str:
    """当前 UTC 时间，秒精度（ISO 8601）"""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


class ExportTicketsError(Exception):
    """导出失败（CLI 退出码 1）"""


def export_tickets(
    *,
    runs_dir: Path,
    run_id: str,
    out_basename: str = DEFAULT_OUT_BASENAME,
    fmt: str = "all",
    actor: str = "cli",
) -> Dict[str, Any]:
    """导出指定 run 的全部工单为 CSV + JSON 双格式

    Args:
        runs_dir: ``runs/`` 根目录
        run_id: 巡检 run id
        out_basename: 输出文件名 basename（不含扩展名）；同时作为 CSV / JSON 前缀
        fmt: ``csv`` / ``json`` / ``all``
        actor: 审计操作者（默认 ``cli``）

    Returns:
        ``{run_id, count, files: {csv?, json?}, audit_record}`` 字典

    Raises:
        ExportTicketsError: run 不存在 / 工单为空 / 非法 fmt
    """
    if fmt not in ("csv", "json", "all"):
        raise ExportTicketsError(
            f"非法 format: {fmt!r}（必须 csv / json / all）"
        )

    tickets = _read_tickets(runs_dir, run_id)
    if not tickets:
        raise ExportTicketsError(
            f"run 暂无工单可导出: run_id={run_id} (runs_dir={runs_dir})"
        )

    exported: Dict[str, str] = {}
    if fmt in ("csv", "all"):
        csv_path = runs_dir / run_id / f"{out_basename}.csv"
        _write_tickets_csv(csv_path, tickets)
        exported["csv"] = str(csv_path)
    if fmt in ("json", "all"):
        json_path = runs_dir / run_id / f"{out_basename}.json"
        _write_tickets_json(json_path, run_id, tickets)
        exported["json"] = str(json_path)

    # 写一行 audit.log（payload_hash 防篡改）
    logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
    audit_record = logger.append(
        action=AuditAction.EXPORT_TICKET,
        actor=actor,
        payload={
            "format": fmt,
            "count": len(tickets),
            "out_basename": out_basename,
            "files": exported,
        },
    )

    return {
        "run_id": run_id,
        "count": len(tickets),
        "files": exported,
        "audit_record": audit_record,
    }


# ---------------------------------------------------------------------------
# argparse CLI 入口
# ---------------------------------------------------------------------------


def _build_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m emr_field_ops.export_tickets",
        description=(
            "导出指定 run 的整改工单为 CSV + JSON 双格式（spec §3 工作闭环）。\n"
            "UTF-8 BOM CSV 可直接 Excel 打开；JSON 含完整 ticket 字段。"
        ),
    )
    parser.add_argument(
        "run_id",
        help="巡检 run_id（对应 runs/<run_id>/ 目录）",
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_OUT_BASENAME,
        help=f"输出文件 basename（不含扩展名，默认 {DEFAULT_OUT_BASENAME}）",
    )
    parser.add_argument(
        "--format",
        choices=["csv", "json", "all"],
        default="all",
        help="导出格式（默认 all：同时输出 csv + json）",
    )
    parser.add_argument(
        "--runs-dir",
        default=os.environ.get("RUNS_DIR", "./runs"),
        help="RUNS_DIR 根目录（默认 ./runs；亦可由环境变量 RUNS_DIR 注入）",
    )
    parser.add_argument(
        "--actor",
        default=os.environ.get("EMR_ACTOR", "cli"),
        help="审计操作者（默认 cli，可被 EMR_ACTOR 环境变量覆盖）",
    )
    return parser


def main(argv: List[str] | None = None) -> int:
    parser = _build_argparser()
    args = parser.parse_args(argv)

    runs_dir = Path(args.runs_dir).resolve()
    try:
        result = export_tickets(
            runs_dir=runs_dir,
            run_id=args.run_id,
            out_basename=args.out,
            fmt=args.format,
            actor=args.actor,
        )
    except ExportTicketsError as exc:
        print(f"[export_tickets] 失败: {exc}", file=sys.stderr)
        return 1

    print(f"[export_tickets] OK  run_id={result['run_id']}  count={result['count']}")
    for kind, path in result["files"].items():
        print(f"  - {kind}: {path}")
    payload_hash = result["audit_record"].get("payload_hash", "")
    print(f"  - audit: {payload_hash[:32]}…  (runs/{result['run_id']}/audit.log)")
    return 0


if __name__ == "__main__":
    sys.exit(main())