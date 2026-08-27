"""emr_field_ops.cli — CLI 子命令分发器

把 4 个子命令（start / status / export / compare-baseline）的同步实现
收口到 ``runner`` 子模块；上层 ``emr_field_ops.main`` 仅做 argparse + 派发。

模块导出：
  - ``run_check_sync``         — start 子命令同步跑巡检
  - ``read_run_status``        — status 子命令读 state.json
  - ``export_run_tickets``     — export 子命令包装 T20
  - ``compare_run_to_baseline``— compare-baseline 子命令包装 T21
  - ``CliError``               — 子命令抛出的业务错误（CLI 退出码 1）
  - ``dispatch_command``       — 把 (command, kwargs) 路由到对应函数

CLI 与 FastAPI / asyncio 完全解耦（spec §4 集成边界）；本模块不引入任何
异步依赖，便于 cron / 手工巡检 / 单元测试。
"""

from __future__ import annotations

from typing import Any, Callable, Dict

from .runner import (
    CliError,
    DEFAULT_ACTOR,
    DEFAULT_RUNS_DIR,
    DEFAULT_RULESET_VERSION,
    compare_run_to_baseline,
    export_run_tickets,
    read_run_status,
    run_check_sync,
)


# 命令 → 处理函数映射表（main.py 解析后调用）
COMMAND_HANDLERS: Dict[str, Callable[..., Dict[str, Any]]] = {
    "start": run_check_sync,
    "status": read_run_status,
    "export": export_run_tickets,
    "compare-baseline": compare_run_to_baseline,
}


SUPPORTED_COMMANDS = tuple(COMMAND_HANDLERS.keys())


def dispatch_command(command: str, **kwargs: Any) -> Dict[str, Any]:
    """按 command 名分发到对应处理函数

    Args:
        command: "start" / "status" / "export" / "compare-baseline"
        **kwargs: 传给对应函数的参数（runs_dir / run_id / ...）

    Returns:
        处理函数返回的 dict

    Raises:
        CliError: command 非法
    """
    handler = COMMAND_HANDLERS.get(command)
    if handler is None:
        raise CliError(
            f"未知 CLI 子命令: {command!r}（支持 {SUPPORTED_COMMANDS}）"
        )
    return handler(**kwargs)


__all__ = [
    "CliError",
    "COMMAND_HANDLERS",
    "DEFAULT_ACTOR",
    "DEFAULT_RUNS_DIR",
    "DEFAULT_RULESET_VERSION",
    "SUPPORTED_COMMANDS",
    "compare_run_to_baseline",
    "dispatch_command",
    "export_run_tickets",
    "read_run_status",
    "run_check_sync",
]