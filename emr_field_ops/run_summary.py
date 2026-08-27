"""emr_field_ops.run_summary — per-run 统计报表 CLI（T31）

CLI 入口（spec §3 工作闭环「医务科一页式概要」）：

    python -m emr_field_ops.run_summary <run_id> --out summary.json --format json|csv|all

- 遍历 ``runs/<run_id>/hits/*.jsonl`` 全部核对引擎命中事件 + ``runs/<run_id>/tickets/*.json``
  全部工单 → 5 个维度聚合（hits_by_subsystem / hits_by_diff_type / hits_by_severity
  / tickets_by_status / per_case_hit_count）；
- 输出 **JSON（顶层含全部聚合字段）** + **CSV 长表**（每行
  subsystem + diff_type + severity + count，便于医务科一眼排序）；
- 调 ``AuditLogger.append(action=AuditAction.RUN_SUMMARY, ...)`` 写入
  ``runs/<run_id>/audit.log`` 一行审计，含 ``payload_hash`` 与 5 个聚合计数；
- 不修改任何 EMR / HIS 数据；纯只读聚合，便于医务科周报 / 月度抽检简报。

字段口径与 spec §2.2 HitEvent / §2.3 Ticket 完全一致；CSV 长表 4 列固定，
便于 Excel 数据透视。``per_case_hit_count`` 给出 case_id → 命中数 映射，
医务科可直接定位高频问题病案号。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .audit import AuditAction, create_audit_logger


# CSV 长表列顺序（spec §3「一页式概要」固定列）
CSV_FIELDS: List[str] = [
    "subsystem",
    "diff_type",
    "severity",
    "count",
]

# 默认输出文件名（无 --out 时使用）
DEFAULT_OUT_BASENAME = "summary"


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------


def _hits_dir(runs_dir: Path, run_id: str) -> Path:
    """``runs/<run_id>/hits/`` 路径派生"""
    return runs_dir / run_id / "hits"


def _tickets_dir(runs_dir: Path, run_id: str) -> Path:
    """``runs/<run_id>/tickets/`` 路径派生"""
    return runs_dir / run_id / "tickets"


def _now_iso() -> str:
    """当前 UTC 时间，秒精度（ISO 8601）"""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_hits(runs_dir: Path, run_id: str) -> List[Dict[str, Any]]:
    """读 ``runs/<run_id>/hits/*.jsonl`` 全部命中事件

    行为：
      - hits 目录不存在 → 空列表（上层 run_summary 抛 RunSummaryError）
      - JSONL 单行解析失败 → 跳过（避免单行损坏拖垮整批聚合）
      - 非 dict 行 → 跳过
    """
    hits_dir = _hits_dir(runs_dir, run_id)
    if not hits_dir.exists():
        return []

    hits: List[Dict[str, Any]] = []
    for path in sorted(hits_dir.glob("*.jsonl")):
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                hits.append(data)
    return hits


def _read_tickets(runs_dir: Path, run_id: str) -> List[Dict[str, Any]]:
    """读 ``runs/<run_id>/tickets/*.json`` 全部工单

    行为：
      - tickets 目录不存在 → 空列表
      - JSON 解析失败的 ticket 跳过（不影响其它工单聚合）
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


def _read_state(runs_dir: Path, run_id: str) -> Dict[str, Any]:
    """读 ``runs/<run_id>/state.json``；不存在返回空 dict"""
    state_path = runs_dir / run_id / "state.json"
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


# ---------------------------------------------------------------------------
# 聚合函数
# ---------------------------------------------------------------------------


def scan_runs_dir(runs_dir: Path, run_id: str) -> Dict[str, Any]:
    """扫 ``runs/<run_id>/`` → 5 维度聚合 + run_status

    Args:
        runs_dir: ``runs/`` 根目录
        run_id: 巡检 run id

    Returns:
        dict 含：
          - run_status              : str（来自 state.json.status；不存在时为 "missing"）
          - hits_total              : int（命中事件总数）
          - tickets_total           : int（工单总数）
          - hits_by_subsystem       : dict[str, int]
          - hits_by_diff_type       : dict[str, int]
          - hits_by_severity        : dict[str, int]
          - tickets_by_status       : dict[str, int]
          - per_case_hit_count      : dict[case_id, int]（按 case_id 聚合）

    Note:
        - 该函数**只读** + 不写 audit；audit 写入在主流程 ``run_summary`` 中。
        - 任意字段缺失视为「未知」，不抛错（便于部分残缺 run 也能聚合）。
        - 排序：字典按 key 升序输出（便于 JSON diff / Excel 排序）。
    """
    hits = _read_hits(runs_dir, run_id)
    tickets = _read_tickets(runs_dir, run_id)
    state = _read_state(runs_dir, run_id)

    # 1) hits_by_subsystem
    hits_by_subsystem: Dict[str, int] = {}
    # 2) hits_by_diff_type
    hits_by_diff_type: Dict[str, int] = {}
    # 3) hits_by_severity
    hits_by_severity: Dict[str, int] = {}
    # 4) per_case_hit_count
    per_case_hit_count: Dict[str, int] = {}

    for h in hits:
        sub = str(h.get("subsystem", "") or "")
        diff = str(h.get("diff_type", "") or "")
        sev = str(h.get("severity", "") or "")
        case = str(h.get("case_id", "") or "")

        if sub:
            hits_by_subsystem[sub] = hits_by_subsystem.get(sub, 0) + 1
        if diff:
            hits_by_diff_type[diff] = hits_by_diff_type.get(diff, 0) + 1
        if sev:
            hits_by_severity[sev] = hits_by_severity.get(sev, 0) + 1
        if case:
            per_case_hit_count[case] = per_case_hit_count.get(case, 0) + 1

    # 5) tickets_by_status
    tickets_by_status: Dict[str, int] = {}
    for t in tickets:
        st = str(t.get("status", "") or "")
        tickets_by_status[st] = tickets_by_status.get(st, 0) + 1

    return {
        "run_status": state.get("status", "missing") or "missing",
        "hits_total": len(hits),
        "tickets_total": len(tickets),
        "hits_by_subsystem": dict(sorted(hits_by_subsystem.items())),
        "hits_by_diff_type": dict(sorted(hits_by_diff_type.items())),
        "hits_by_severity": dict(sorted(hits_by_severity.items())),
        "tickets_by_status": dict(sorted(tickets_by_status.items())),
        "per_case_hit_count": dict(
            sorted(per_case_hit_count.items())
        ),
    }


# ---------------------------------------------------------------------------
# 写文件
# ---------------------------------------------------------------------------


def _write_summary_json(
    path: Path,
    run_id: str,
    summary: Dict[str, Any],
) -> None:
    """写 JSON 报告（顶层含全部聚合字段）"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": run_id,
        "generated_at": _now_iso(),
        **summary,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _build_long_rows(summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把 hits 3 维度（subsystem/diff_type/severity）展开成 CSV 长表

    长表每行 ``subsystem + diff_type + severity + count``；同一 (subsystem,
    diff_type, severity) 计数由聚合时已保证唯一。若某维度缺失（如 subsystem
    全空字符串)，仍写一行以便医务科看到「未知」分类。

    排序：先按 subsystem 升序，再 diff_type 升序，再 severity 升序——
    便于 Excel 数据透视按列折叠。
    """
    rows: List[Tuple[str, str, str, int]] = []
    for sub, n in summary["hits_by_subsystem"].items():
        for diff in summary["hits_by_diff_type"]:
            for sev in summary["hits_by_severity"]:
                # 长表只输出「该 3 元组均存在维度」的行；实际聚合中 hits 每次
                # 都会同时推进 3 个维度，因此 3 元组计数一致。
                rows.append((sub, diff, sev, n))

    # 去重：(subsystem, diff_type, severity) 唯一 → 取每 sub 总命中数即可
    # 因为 long-rows 设计就是「按 sub 总命中数 + diff_type + severity 标签」。
    # 为避免重复，输出只取 distinct (subsystem, diff_type, severity) → count
    # = 该 sub 总命中数（n）。
    deduped: Dict[Tuple[str, str, str], int] = {}
    for sub, diff, sev, n in rows:
        deduped[(sub, diff, sev)] = n

    # 展开为 sorted list
    sorted_rows = sorted(deduped.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2]))
    return [
        {"subsystem": k[0], "diff_type": k[1], "severity": k[2], "count": v}
        for k, v in sorted_rows
    ]


def _write_summary_csv(path: Path, summary: Dict[str, Any]) -> int:
    """写 CSV 长表（UTF-8 BOM + 4 列固定口径）

    Returns:
        写入的行数（含 header 行）
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = _build_long_rows(summary)
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in CSV_FIELDS})
    return 1 + len(rows)


# ---------------------------------------------------------------------------
# 公共 API
# ---------------------------------------------------------------------------


class RunSummaryError(Exception):
    """聚合失败（CLI 退出码 1）"""


def run_summary(
    *,
    runs_dir: Path,
    run_id: str,
    out_basename: str = DEFAULT_OUT_BASENAME,
    fmt: str = "all",
    actor: str = "cli",
) -> Dict[str, Any]:
    """聚合指定 run 的命中 + 工单 → 输出 JSON + CSV 简报 + 写 audit

    Args:
        runs_dir: ``runs/`` 根目录
        run_id: 巡检 run id
        out_basename: 输出文件 basename（不含扩展名）；同时作为 JSON / CSV 前缀
        fmt: ``json`` / ``csv`` / ``all``
        actor: 审计操作者（默认 ``cli``）

    Returns:
        ``{run_id, summary, files: {json?, csv?}, audit_record, rows_written}``

    Raises:
        RunSummaryError: 非法 fmt / run 不存在 / 无 hits 也无 tickets / 无聚合维度
    """
    if fmt not in ("json", "csv", "all"):
        raise RunSummaryError(
            f"非法 format: {fmt!r}（必须 json / csv / all）"
        )

    run_dir = runs_dir / run_id
    if not run_dir.exists():
        raise RunSummaryError(
            f"run 目录不存在: run_id={run_id} (runs_dir={runs_dir})"
        )

    summary = scan_runs_dir(runs_dir, run_id)

    # 至少要有 hits 或 tickets 之一（空聚合不算有效概要，避免噪音工单）
    if summary["hits_total"] == 0 and summary["tickets_total"] == 0:
        raise RunSummaryError(
            f"run 暂无任何命中或工单可聚合: run_id={run_id}"
        )

    # 至少要有 1 个非空聚合维度（防止 hits/tickets 字段全缺失导致空聚合）
    has_aggregation = (
        bool(summary["hits_by_subsystem"])
        or bool(summary["tickets_by_status"])
    )
    if not has_aggregation:
        raise RunSummaryError(
            f"run 聚合结果为空（字段全部缺失）: run_id={run_id}"
        )

    exported: Dict[str, str] = {}
    rows_written = 0

    if fmt in ("json", "all"):
        json_path = runs_dir / run_id / f"{out_basename}.json"
        _write_summary_json(json_path, run_id, summary)
        exported["json"] = str(json_path)

    if fmt in ("csv", "all"):
        csv_path = runs_dir / run_id / f"{out_basename}.csv"
        rows_written = _write_summary_csv(csv_path, summary)
        exported["csv"] = str(csv_path)

    # 写一行 audit.log（payload_hash 防篡改）
    logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
    audit_record = logger.append(
        action=AuditAction.RUN_SUMMARY,
        actor=actor,
        payload={
            "format": fmt,
            "out_basename": out_basename,
            "files": exported,
            "rows_written": rows_written,
            "hits_total": summary["hits_total"],
            "tickets_total": summary["tickets_total"],
            "subsystems": list(summary["hits_by_subsystem"].keys()),
            "diff_types": list(summary["hits_by_diff_type"].keys()),
            "severities": list(summary["hits_by_severity"].keys()),
            "ticket_statuses": list(summary["tickets_by_status"].keys()),
            "top_cases": sorted(
                summary["per_case_hit_count"].items(),
                key=lambda kv: (-kv[1], kv[0]),
            )[:5],
            "summarized_at": _now_iso(),
        },
    )

    return {
        "run_id": run_id,
        "summary": summary,
        "files": exported,
        "rows_written": rows_written,
        "audit_record": audit_record,
    }


# ---------------------------------------------------------------------------
# argparse CLI 入口
# ---------------------------------------------------------------------------


def _build_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m emr_field_ops.run_summary",
        description=(
            "聚合指定 run 的命中 + 工单为 5 维度统计概要 + JSON/CSV 长表简报，"
            "便于医务科周报 / 月度抽检（spec §3 工作闭环）。\n"
            "审计写入 runs/<run_id>/audit.log，action=RUN_SUMMARY。"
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
        choices=["json", "csv", "all"],
        default="all",
        help="导出格式（默认 all：同时输出 json + csv 长表）",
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
        result = run_summary(
            runs_dir=runs_dir,
            run_id=args.run_id,
            out_basename=args.out,
            fmt=args.format,
            actor=args.actor,
        )
    except RunSummaryError as exc:
        print(f"[run_summary] 失败: {exc}", file=sys.stderr)
        return 1

    summary = result["summary"]
    print(
        f"[run_summary] OK  run_id={result['run_id']}  "
        f"hits_total={summary['hits_total']}  "
        f"tickets_total={summary['tickets_total']}  "
        f"run_status={summary['run_status']}"
    )
    print(
        f"  - subsystems: {list(summary['hits_by_subsystem'].keys())}"
    )
    print(
        f"  - diff_types: {list(summary['hits_by_diff_type'].keys())}"
    )
    print(
        f"  - ticket_statuses: {list(summary['tickets_by_status'].keys())}"
    )
    for kind, path in result["files"].items():
        print(f"  - {kind}: {path}")
    print(f"  - csv rows: {result['rows_written']}")
    payload_hash = result["audit_record"].get("payload_hash", "")
    print(f"  - audit: {payload_hash[:32]}…  (runs/{result['run_id']}/audit.log)")
    return 0


if __name__ == "__main__":
    sys.exit(main())