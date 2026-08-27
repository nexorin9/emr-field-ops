"""emr_field_ops.cli.runner — CLI 模式下的 start / status / export / compare 实现

CLI 与 FastAPI / asyncio 解耦：本模块提供 4 个**同步**入口函数：

  - ``run_check_sync``    — 派发核对器跑一次巡检（替代 T8 ``_run_check_coroutine`` 的同步版）
  - ``read_run_status``   — 读取 runs/<run_id>/state.json
  - ``export_run_tickets`` — 调用 T20 ``export_tickets.export_tickets``
  - ``compare_run_to_baseline`` — 调用 T21 ``compare_baseline.compare_baseline``

设计要点（spec §3 工作闭环 + §4 closure_dimensions）：
  - start 完全跑通后写 audit.log（actor="cli"）+ state.json 终态（done/partial_fail）；
  - status 不修改任何文件；
  - export / compare-baseline 是薄包装，全部逻辑在 T20/T21 内部，便于单测与回归；
  - 状态机白名单推进与 T8 API 路由完全一致（同一 ``RunStateMachine``）。

注：本模块**不**含 argparse；上层 ``main.py`` 解析 argv 后调用这里。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Set

from ..audit import AuditAction, append_audit, create_audit_logger
from ..compare_baseline import (
    CompareBaselineError,
    compare_baseline as _compare_baseline_fn,
)
from ..export_tickets import (
    DEFAULT_OUT_BASENAME as _EXPORT_DEFAULT_OUT,
    ExportTicketsError,
    export_tickets as _export_tickets_fn,
)
from ..factory import CheckerFactory
from ..sources import LocalSampleSource, RestEMRSource
from ..sources.base import EMRFieldSource, EMRSourceError
from ..state import InvalidTransition, RunStateMachine, RunStatus


# ---------------------------------------------------------------------------
# 配置加载 / 路径工具
# ---------------------------------------------------------------------------


DEFAULT_RUNS_DIR = "./runs"
DEFAULT_ACTOR = "cli"
DEFAULT_RULESET_VERSION = "rs-v1"


class CliError(Exception):
    """CLI 子命令执行的业务错误（退出码 1）"""


def _resolve_runs_dir(runs_dir: str | os.PathLike[str] | None) -> Path:
    """解析 runs_dir：None → 环境变量 RUNS_DIR → ./runs"""
    if runs_dir is None:
        runs_dir = os.environ.get("RUNS_DIR", DEFAULT_RUNS_DIR)
    return Path(runs_dir).resolve()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_config(config_path: Path) -> Dict[str, Any]:
    """加载 config.json：subsystems + ids 必填，其余字段兜底"""
    if not config_path.exists():
        raise CliError(f"config.json 不存在: {config_path}")
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CliError(f"config.json 解析失败: {exc}") from exc
    if not isinstance(raw, dict):
        raise CliError(f"config.json 顶层必须是 dict，实际 {type(raw).__name__}")

    subsystems = raw.get("subsystems") or []
    ids = raw.get("ids") or []
    if not subsystems or not ids:
        raise CliError(
            "config.json 必填字段缺失：subsystems 与 ids 均为非空列表"
        )
    return {
        "run_id": raw.get("run_id", ""),
        "subsystems": list(subsystems),
        "ids": list(ids),
        "time_window": raw.get("time_window") or {},
        "login_type": raw.get("login_type") or "sso",
        "crawl_type": raw.get("crawl_type") or "search",
        "keywords": raw.get("keywords") or [],
        "ruleset_version": raw.get("ruleset_version") or DEFAULT_RULESET_VERSION,
    }


def _build_emr_source() -> EMRFieldSource:
    """按 EMR_SOURCE 环境变量构造数据源；默认 LocalSampleSource

    与 api/main.py::_build_emr_source 同语义，CLI 路径独立保留以便：
      - 测试中可直接用 LocalSampleSource；
      - EMR_SOURCE=rest 未配置时回退到 local（防启动失败）。
    """
    src = (os.environ.get("EMR_SOURCE") or "local").lower()
    if src == "rest":
        try:
            return RestEMRSource(
                base_url=os.environ.get("EMR_HTTP_BASE"),
                token=os.environ.get("EMR_HTTP_TOKEN"),
            )
        except EMRSourceError:
            return LocalSampleSource()
    return LocalSampleSource()


def _config_path(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id / "config.json"


def _state_path(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id / "state.json"


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# start — 同步跑一次巡检
# ---------------------------------------------------------------------------


def run_check_sync(
    *,
    runs_dir: Path,
    run_id: str,
    config: Dict[str, Any],
    emr_source: EMRFieldSource | None = None,
    actor: str = DEFAULT_ACTOR,
) -> Dict[str, Any]:
    """CLI 模式同步跑巡检（替代 T8 ``_run_check_coroutine`` 的同步版）

    Args:
        runs_dir: ``runs/`` 根目录
        run_id: 巡检 run 标识
        config: 已校验的巡检配置（subsystems / ids / ...）
        emr_source: 数据源（None → 按 EMR_SOURCE 自动构造）
        actor: 审计操作者（默认 ``cli``）

    Returns:
        最终 state 字典（含 status / hits_total / failed_subsystems / ...）

    Raises:
        CliError: run_id 非法 / config 校验失败 / 状态机非法转移
    """
    if not run_id or not isinstance(run_id, str):
        raise CliError(f"run_id 必须是非空字符串: {run_id!r}")

    subsystems: List[str] = list(config["subsystems"])
    ids: List[str] = list(config["ids"])

    # subsystem 必须在 CRAWLERS 字典里
    available = set(CheckerFactory.available_subsystems())
    for sub in subsystems:
        if sub not in available:
            raise CliError(
                f"非法 subsystem: {sub!r}（可用 {sorted(available)}）"
            )

    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "archive").mkdir(parents=True, exist_ok=True)

    if emr_source is None:
        emr_source = _build_emr_source()

    # 1) 写 config.json
    full_config = {
        "run_id": run_id,
        "subsystems": subsystems,
        "ids": ids,
        "time_window": config.get("time_window") or {},
        "login_type": config.get("login_type") or "sso",
        "crawl_type": config.get("crawl_type") or "search",
        "keywords": config.get("keywords") or [],
        "ruleset_version": config.get("ruleset_version") or DEFAULT_RULESET_VERSION,
    }
    _write_json(_config_path(runs_dir, run_id), full_config)

    # 2) 写初始 state.json (pending)
    state_path = _state_path(runs_dir, run_id)
    state: Dict[str, Any] = {
        "run_id": run_id,
        "status": RunStatus.PENDING.value,
        "subsystems": subsystems,
        "ids": ids,
        "total_cases": len(ids) * len(subsystems),
        "started_at": _now_iso(),
        "finished_at": None,
        "hits_total": 0,
        "failed_subsystems": [],
        "source": emr_source.name,
    }
    _write_json(state_path, state)

    # 3) 审计 START_CHECK
    append_audit(
        runs_dir=runs_dir,
        run_id=run_id,
        action=AuditAction.START_CHECK,
        actor=actor,
        payload={
            "subsystems": subsystems,
            "ids_count": len(ids),
            "source": emr_source.name,
            "mode": "cli",
        },
    )

    # 4) pending → running
    sm = RunStateMachine()
    try:
        sm.transition(RunStatus.PENDING, RunStatus.RUNNING)
    except InvalidTransition as exc:
        raise CliError(f"状态机非法转移: {exc}") from exc
    state["status"] = RunStatus.RUNNING.value
    _write_json(state_path, state)

    # 5) 同步派发核对器
    hits_total = 0
    failed_subsystems: Set[str] = set()
    crashed = False
    try:
        for case_id in ids:
            for sub in subsystems:
                # 数据源拉取
                try:
                    case = emr_source.fetch_case(sub, case_id)
                except FileNotFoundError:
                    continue
                except EMRSourceError:
                    failed_subsystems.add(sub)
                    continue
                except Exception:
                    failed_subsystems.add(sub)
                    continue

                # 核对器派发
                try:
                    checker = CheckerFactory.create_checker(sub)
                except KeyError:
                    failed_subsystems.add(sub)
                    continue

                # 显式注入 runs_dir（避免 checker 模块级 DEFAULT_RUNS_DIR 漂移）
                checker.runs_dir = runs_dir
                case["__run_id__"] = run_id

                try:
                    hits = checker.run(case)
                except Exception:
                    failed_subsystems.add(sub)
                    continue

                if isinstance(hits, list):
                    hits_total += len(hits)

        # running → done / partial_fail
        next_status = (
            RunStatus.PARTIAL_FAIL if failed_subsystems else RunStatus.DONE
        )
        sm.transition(RunStatus.RUNNING, next_status)
        state["status"] = next_status.value
        state["finished_at"] = _now_iso()
        state["hits_total"] = hits_total
        state["failed_subsystems"] = sorted(failed_subsystems)
        _write_json(state_path, state)
    except Exception:
        crashed = True
        try:
            sm.transition(RunStatus.RUNNING, RunStatus.PARTIAL_FAIL)
            state["status"] = RunStatus.PARTIAL_FAIL.value
        except InvalidTransition:
            pass
        state["finished_at"] = _now_iso()
        state["hits_total"] = hits_total
        state["failed_subsystems"] = sorted(failed_subsystems)
        state["crashed"] = True
        _write_json(state_path, state)

    # 6) 审计 RUN_COMPLETE（或 RUN_CRASHED）
    if crashed:
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.STOP_CHECK,  # 用 STOP_CHECK 表示异常中断（语义对等）
            actor=actor,
            payload={
                "from": RunStatus.RUNNING.value,
                "hits_total": hits_total,
                "failed_subsystems": sorted(failed_subsystems),
                "crashed": True,
                "mode": "cli",
            },
        )
    else:
        # 用 RUN_SUMMARY 类型的 audit 不存在，复用 STOP_CHECK 也不行；这里用
        # append_audit 的 payload 表达「完成」：action=START_CHECK + payload 标记 complete
        # 也可以新增 AuditAction.RUN_COMPLETE；为最小变更，沿用 START_CHECK 但
        # payload 加 complete=true。
        append_audit(
            runs_dir=runs_dir,
            run_id=run_id,
            action=AuditAction.START_CHECK,
            actor=actor,
            payload={
                "event": "run_complete",
                "status": state["status"],
                "hits_total": hits_total,
                "failed_subsystems": sorted(failed_subsystems),
                "mode": "cli",
            },
        )

    return state


# ---------------------------------------------------------------------------
# status — 读取 state.json
# ---------------------------------------------------------------------------


def read_run_status(
    runs_dir: Path,
    run_id: str,
) -> Dict[str, Any]:
    """读取 runs/<run_id>/state.json

    Returns:
        state.json 内容；run 不存在 → 空 dict

    Raises:
        CliError: state.json 存在但解析失败
    """
    state_path = _state_path(runs_dir, run_id)
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CliError(f"state.json 解析失败: {state_path}: {exc}") from exc


# ---------------------------------------------------------------------------
# export — 包装 T20 export_tickets
# ---------------------------------------------------------------------------


def export_run_tickets(
    *,
    runs_dir: Path,
    run_id: str,
    out_basename: str = _EXPORT_DEFAULT_OUT,
    fmt: str = "all",
    actor: str = DEFAULT_ACTOR,
) -> Dict[str, Any]:
    """包装 T20 ``export_tickets.export_tickets``"""
    try:
        return _export_tickets_fn(
            runs_dir=runs_dir,
            run_id=run_id,
            out_basename=out_basename,
            fmt=fmt,
            actor=actor,
        )
    except ExportTicketsError as exc:
        raise CliError(str(exc)) from exc


# ---------------------------------------------------------------------------
# compare-baseline — 包装 T21 compare_baseline
# ---------------------------------------------------------------------------


def compare_run_to_baseline(
    *,
    runs_dir: Path,
    run_id: str,
    baseline_path: Path,
    out_basename: str = "baseline_diff",
    actor: str = DEFAULT_ACTOR,
) -> Dict[str, Any]:
    """包装 T21 ``compare_baseline.compare_baseline``"""
    try:
        return _compare_baseline_fn(
            runs_dir=runs_dir,
            run_id=run_id,
            baseline_path=baseline_path,
            out_basename=out_basename,
            actor=actor,
        )
    except CompareBaselineError as exc:
        raise CliError(str(exc)) from exc


__all__ = [
    "CliError",
    "DEFAULT_ACTOR",
    "DEFAULT_RUNS_DIR",
    "DEFAULT_RULESET_VERSION",
    "compare_run_to_baseline",
    "export_run_tickets",
    "read_run_status",
    "run_check_sync",
    "_load_config",  # 便于测试
]