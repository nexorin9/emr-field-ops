"""emr_field_ops.main — CLI 入口（4 个子命令：start / status / export / compare-baseline）

替换 T3 阶段的占位实现。设计要点（spec §3 工作闭环 + §4 closure_dimensions）：

- **start**：从 ``--config config.json`` 读巡检配置，调用
  ``cli.runner.run_check_sync`` 同步跑一遍核对（不依赖 asyncio / FastAPI）；
  跑通后写 ``state.json``（done/partial_fail）+ ``audit.log``；
- **status**：读 ``runs/<run_id>/state.json``，打印 ``run_id`` + ``status`` +
  ``hits_total`` + ``failed_subsystems``；
- **export**：调 ``cli.runner.export_run_tickets``（薄包装 T20
  ``export_tickets.export_tickets``），CSV + JSON 双格式导出工单；
- **compare-baseline**：调 ``cli.runner.compare_run_to_baseline``（薄包装 T21
  ``compare_baseline.compare_baseline``），Excel 台账 vs 巡检 hits 差异对照。

CLI 退出码：
  - 0：成功
  - 1：业务错误（CliError / 子命令内部 ValueError）
  - 2：argparse 自身错误（参数非法）

参考 MediaCrawler/main.py:137-154 的 ``CrawlerFactory`` 字典派发模式；
本项目用 ``cli.COMMAND_HANDLERS`` 同构字典派发到 4 个处理函数。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from .cli import (
    CliError,
    DEFAULT_ACTOR,
    DEFAULT_RUNS_DIR,
    SUPPORTED_COMMANDS,
    compare_run_to_baseline,
    export_run_tickets,
    read_run_status,
    run_check_sync,
)
from .cli.runner import _load_config


# ---------------------------------------------------------------------------
# argparse 构造
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    """构造 argparse parser（4 个子命令 + 通用 --runs-dir / --actor）"""
    parser = argparse.ArgumentParser(
        prog="emr-field-ops",
        description=(
            "电子病历现场作业系统 CLI：派发核对器 / 查 run 状态 / 导出工单 / 比对 Excel 台账。"
            "源产品主能力对齐 MediaCrawler/main.py 字典派发模式；本项目"
            "替换为 EMR 子系统字典派发（spec §6 参考地基）。"
        ),
    )

    # 全局参数（任意子命令可用）
    parser.add_argument(
        "--runs-dir",
        default=os.environ.get("RUNS_DIR", DEFAULT_RUNS_DIR),
        help=f"RUNS_DIR 根目录（默认 {DEFAULT_RUNS_DIR}；亦可由环境变量 RUNS_DIR 注入）",
    )
    parser.add_argument(
        "--actor",
        default=os.environ.get("EMR_ACTOR", DEFAULT_ACTOR),
        help=f"审计操作者（默认 {DEFAULT_ACTOR}；亦可由环境变量 EMR_ACTOR 注入）",
    )

    subparsers = parser.add_subparsers(
        dest="command", required=True, metavar="<subcommand>"
    )

    # start <run_id> --config config.json
    start = subparsers.add_parser(
        "start",
        help="按 config.json 派发核对器跑一次巡检（同步模式，无 FastAPI / 无 asyncio）",
    )
    start.add_argument("run_id", help="巡检 run 标识（如 r-2026-08-27-001）")
    start.add_argument(
        "--config",
        required=True,
        help="巡检配置 JSON 路径（含 subsystems / ids / time_window / keywords）",
    )

    # status <run_id>
    status = subparsers.add_parser(
        "status",
        help="查看指定 run 的当前状态（pending/running/done/partial_fail/cancelled）",
    )
    status.add_argument("run_id", help="巡检 run 标识")

    # export <run_id> --out tickets.csv --format csv|json|all
    export = subparsers.add_parser(
        "export",
        help="导出工单明细（CSV + JSON 双格式，T20 export_tickets 实现）",
    )
    export.add_argument("run_id", help="巡检 run 标识")
    export.add_argument(
        "--out",
        default="tickets",
        help="输出文件 basename（不含扩展名，默认 tickets）",
    )
    export.add_argument(
        "--format",
        choices=("csv", "json", "all"),
        default="all",
        help="导出格式（默认 all：CSV + JSON 双格式）",
    )

    # compare-baseline <run_id> --baseline xlsx_path --out diff.csv
    compare = subparsers.add_parser(
        "compare-baseline",
        help="Excel 台账 vs EMR 巡检 hits 差异对照（T21 compare_baseline 实现）",
    )
    compare.add_argument("run_id", help="巡检 run 标识")
    compare.add_argument(
        "--baseline",
        required=True,
        help="医务科 Excel 台账 xlsx 路径",
    )
    compare.add_argument(
        "--out",
        default="baseline_diff",
        help="差异对照表输出 basename（不含扩展名，默认 baseline_diff）",
    )

    return parser


# ---------------------------------------------------------------------------
# 子命令处理函数（薄包装 cli.runner.* + 输出格式化）
# ---------------------------------------------------------------------------


def _dispatch_start(args: argparse.Namespace) -> int:
    """start 子命令：加载 config → 跑核对 → 打印 state"""
    config_path = Path(args.config).resolve()
    try:
        config = _load_config(config_path)
    except CliError as exc:
        print(f"[start] 失败: {exc}", file=sys.stderr)
        return 1
    # 把 run_id 注入 config（CLI argv 优先于 config.json 内的 run_id 字段）
    config["run_id"] = args.run_id

    runs_dir = Path(args.runs_dir).resolve()
    try:
        state = run_check_sync(
            runs_dir=runs_dir,
            run_id=args.run_id,
            config=config,
            actor=args.actor,
        )
    except CliError as exc:
        print(f"[start] 失败: {exc}", file=sys.stderr)
        return 1

    print(
        f"[start] OK  run_id={state['run_id']}  status={state['status']}  "
        f"hits_total={state['hits_total']}  failed={state.get('failed_subsystems', [])}"
    )
    print(f"  - state: {runs_dir / state['run_id'] / 'state.json'}")
    print(f"  - hits:  {runs_dir / state['run_id'] / 'hits'}/")
    print(f"  - audit: {runs_dir / state['run_id'] / 'audit.log'}")
    return 0


def _dispatch_status(args: argparse.Namespace) -> int:
    """status 子命令：读 state.json → 打印状态"""
    runs_dir = Path(args.runs_dir).resolve()
    try:
        state = read_run_status(runs_dir, args.run_id)
    except CliError as exc:
        print(f"[status] 失败: {exc}", file=sys.stderr)
        return 1

    if not state:
        print(f"[status] run 不存在: run_id={args.run_id}", file=sys.stderr)
        return 1

    print(
        f"[status] run_id={state.get('run_id')}  "
        f"status={state.get('status')}  "
        f"hits_total={state.get('hits_total', 0)}  "
        f"failed_subsystems={state.get('failed_subsystems', [])}"
    )
    print(
        f"  - started_at: {state.get('started_at')}  "
        f"finished_at: {state.get('finished_at')}"
    )
    return 0


def _dispatch_export(args: argparse.Namespace) -> int:
    """export 子命令：CSV + JSON 双格式导出工单"""
    runs_dir = Path(args.runs_dir).resolve()
    try:
        result = export_run_tickets(
            runs_dir=runs_dir,
            run_id=args.run_id,
            out_basename=args.out,
            fmt=args.format,
            actor=args.actor,
        )
    except CliError as exc:
        print(f"[export] 失败: {exc}", file=sys.stderr)
        return 1

    print(
        f"[export] OK  run_id={result['run_id']}  "
        f"count={result['count']}  format={args.format}"
    )
    for kind, path in result["files"].items():
        print(f"  - {kind}: {path}")
    payload_hash = result["audit_record"].get("payload_hash", "")
    print(f"  - audit: {payload_hash[:32]}…  ({runs_dir / result['run_id'] / 'audit.log'})")
    return 0


def _dispatch_compare_baseline(args: argparse.Namespace) -> int:
    """compare-baseline 子命令：xlsx vs hits 差异对照"""
    runs_dir = Path(args.runs_dir).resolve()
    baseline_path = Path(args.baseline).resolve()

    try:
        result = compare_run_to_baseline(
            runs_dir=runs_dir,
            run_id=args.run_id,
            baseline_path=baseline_path,
            out_basename=args.out,
            actor=args.actor,
        )
    except CliError as exc:
        print(f"[compare-baseline] 失败: {exc}", file=sys.stderr)
        return 1

    counts = result["counts"]
    print(
        f"[compare-baseline] OK  run_id={result['run_id']}  "
        f"rows={result['rows_written']}  "
        f"both={counts['both']} "
        f"crawler_only={counts['crawler_only']} "
        f"baseline_only={counts['baseline_only']}"
    )
    print(f"  - csv: {result['csv_path']}")
    payload_hash = result["audit_record"].get("payload_hash", "")
    print(f"  - audit: {payload_hash[:32]}…  ({runs_dir / result['run_id'] / 'audit.log'})")
    return 0


# 命令 → 处理函数映射（与 cli.COMMAND_HANDLERS 同构）
_DISPATCH: Dict[str, Any] = {
    "start": _dispatch_start,
    "status": _dispatch_status,
    "export": _dispatch_export,
    "compare-baseline": _dispatch_compare_baseline,
}


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI 主入口

    Args:
        argv: 参数列表（None → 用 sys.argv[1:]）

    Returns:
        退出码（0 成功 / 1 业务错误 / 2 argparse 错误）
    """
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse 调 sys.exit(code) 退出；捕获后保留原始退出码：
        #   code=0  → argparse --help 正常退出 → 返回 0
        #   code=2  → argparse 拒绝非法参数 → 返回 2
        #   None    → argparse 默认 → 视作 0
        code = getattr(exc, "code", 2)
        if code is None:
            code = 0
        try:
            return int(code)
        except (TypeError, ValueError):
            return 2

    handler = _DISPATCH.get(args.command)
    if handler is None:
        print(
            f"未知子命令: {args.command!r}（支持 {sorted(_DISPATCH)}）",
            file=sys.stderr,
        )
        return 1
    try:
        return int(handler(args))
    except CliError as exc:
        print(f"[{args.command}] 失败: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("用户中断", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())