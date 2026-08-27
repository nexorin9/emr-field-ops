"""emr_field_ops.api.routers.check — 巡检启停 / 状态 / WebSocket 实时命中流

路由（spec.md §6 参考地基 + T8）：
  - POST /api/check/start     写 runs/<run_id>/config.json + 启动协程
  - POST /api/check/stop/{run_id}  置 run 状态 cancelled
  - GET  /api/check/status/{run_id}  返回 state.json 内容
  - WS   /api/check/ws/{run_id}   实时推送 HitEvent JSON + ping/pong 心跳

设计要点：
  - 启动协程用 asyncio.create_task；run 状态机由 state.py 强制白名单推进。
  - WebSocket 推送走进程内 asyncio.Queue 列表（每个 WS 客户端一个 queue）；
    T27 任务会替换为统一的 EventBus。本任务保证推送可达 + 心跳稳定。
  - 命中事件由 CheckerFactory 派发 + LocalSampleSource 拉取病例 → emit_hit。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from ...factory import CheckerFactory
from ...sources.base import EMRFieldSource, EMRSourceError
from ...state import (
    InvalidTransition,
    RunStateMachine,
    RunStatus,
)
from ..audit_io import AuditAction, append_audit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/check", tags=["check"])


# ---------------------------------------------------------------------------
# 工具：run_id 生成 / state.json 读写
# ---------------------------------------------------------------------------


def _new_run_id() -> str:
    """生成 run_id（r-YYYYMMDD-HHMMSS-<6 hex>）"""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    suffix = secrets.token_hex(3)
    return f"r-{ts}-{suffix}"


def _runs_dir(request: Request) -> Path:
    return Path(request.app.state.runs_dir)


def _emr_source(request: Request) -> EMRFieldSource:
    return request.app.state.emr_source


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


def _config_path(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id / "config.json"


def _state_path(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id / "state.json"


def _tickets_dir(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id / "tickets"


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@router.post("/start")
async def start_check(payload: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """启动一次巡检

    Body（与 spec.md §2.1 对齐）：
      {
        "run_id": "r-2026-08-27-001",          # 可选；缺省时服务端生成
        "subsystems": ["emr_case首页", ...],   # 必填
        "ids": ["DA20260800123", ...],         # 必填
        "time_window": {...},                  # 可选
        "login_type": "sso",                   # 可选
        "crawl_type": "search",                # 可选
        "keywords": ["首页缺项", ...],         # 可选
        "ruleset_version": "rs-v3"             # 可选
      }

    Returns:
      {"run_id": "...", "status": "pending"}
    """
    runs_dir = _runs_dir(request)
    run_id = payload.get("run_id") or _new_run_id()
    subsystems = payload.get("subsystems") or []
    ids = payload.get("ids") or []
    if not subsystems or not ids:
        raise HTTPException(
            status_code=422,
            detail="subsystems 与 ids 均为必填",
        )

    # 合法性校验：subsystem 必须在 CRAWLERS 字典里
    available = set(CheckerFactory.available_subsystems())
    for sub in subsystems:
        if sub not in available:
            raise HTTPException(
                status_code=422,
                detail=f"非法 subsystem: {sub!r}（可用 {sorted(available)}）",
            )

    # 写 config.json
    config = {
        "run_id": run_id,
        "subsystems": subsystems,
        "ids": ids,
        "time_window": payload.get("time_window") or {},
        "login_type": payload.get("login_type") or "sso",
        "crawl_type": payload.get("crawl_type") or "search",
        "keywords": payload.get("keywords") or [],
        "ruleset_version": payload.get("ruleset_version") or "rs-v1",
    }
    _write_json(_config_path(runs_dir, run_id), config)

    # 写初始 state.json（pending）
    state = {
        "run_id": run_id,
        "status": RunStatus.PENDING.value,
        "subsystems": subsystems,
        "ids": ids,
        "total_cases": len(ids) * len(subsystems),
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "finished_at": None,
        "hits_total": 0,
    }
    _write_json(_state_path(runs_dir, run_id), state)

    # 审计：START_CHECK
    append_audit(
        runs_dir=runs_dir,
        run_id=run_id,
        action=AuditAction.START_CHECK,
        actor="api",
        payload={"subsystems": subsystems, "ids_count": len(ids)},
    )

    # 启动后台协程跑核对
    asyncio.create_task(
        _run_check_coroutine(
            runs_dir=runs_dir,
            run_id=run_id,
            config=config,
            emr_source=_emr_source(request),
            hub=request.app.state.ws_hub,
        )
    )

    return {"run_id": run_id, "status": RunStatus.PENDING.value}


@router.post("/stop/{run_id}")
async def stop_check(run_id: str, request: Request) -> Dict[str, Any]:
    """取消一个 pending/running 的 run"""
    runs_dir = _runs_dir(request)
    state_path = _state_path(runs_dir, run_id)
    state = _read_json(state_path)
    if not state:
        raise HTTPException(status_code=404, detail=f"run_id 不存在: {run_id}")

    frm = RunStatus(state.get("status", "pending"))
    sm = RunStateMachine()
    try:
        sm.transition(frm, RunStatus.CANCELLED)
    except InvalidTransition as exc:
        raise HTTPException(
            status_code=422,
            detail=f"run 状态非法转移: {exc}",
        )

    state["status"] = RunStatus.CANCELLED.value
    state["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _write_json(state_path, state)

    append_audit(
        runs_dir=runs_dir,
        run_id=run_id,
        action=AuditAction.STOP_CHECK,
        actor="api",
        payload={"from": frm.value},
    )
    return {"run_id": run_id, "status": RunStatus.CANCELLED.value}


@router.get("/status/{run_id}")
async def get_check_status(run_id: str, request: Request) -> Dict[str, Any]:
    """读取 runs/<run_id>/state.json"""
    runs_dir = _runs_dir(request)
    state = _read_json(_state_path(runs_dir, run_id))
    if not state:
        raise HTTPException(status_code=404, detail=f"run_id 不存在: {run_id}")
    return state


# ---------------------------------------------------------------------------
# 后台核对协程
# ---------------------------------------------------------------------------


async def _run_check_coroutine(
    *,
    runs_dir: Path,
    run_id: str,
    config: Dict[str, Any],
    emr_source: EMRFieldSource,
    hub: "WebSocketHub",
) -> None:
    """异步跑一遍核对（按 subsystem × case_id 派发核对器）"""
    state_path = _state_path(runs_dir, run_id)
    sm = RunStateMachine()

    # pending → running
    state = _read_json(state_path)
    frm = RunStatus(state["status"])
    try:
        sm.transition(frm, RunStatus.RUNNING)
    except InvalidTransition:
        return
    state["status"] = RunStatus.RUNNING.value
    _write_json(state_path, state)
    await hub.broadcast(run_id, {"event": "status", "status": "running"})

    hits_total = 0
    failed_subsystems: Set[str] = set()
    try:
        for case_id in config["ids"]:
            for sub in config["subsystems"]:
                # 1) 数据源拉取
                try:
                    case = emr_source.fetch_case(sub, case_id)
                except FileNotFoundError:
                    case = None
                    await hub.broadcast(
                        run_id,
                        {
                            "event": "info",
                            "level": "info",
                            "msg": f"{sub}: 样例不存在 case_id={case_id}，跳过",
                        },
                    )
                except EMRSourceError as exc:
                    failed_subsystems.add(sub)
                    await hub.broadcast(
                        run_id,
                        {
                            "event": "error",
                            "level": "error",
                            "msg": f"{sub}: 数据源异常 {exc}",
                        },
                    )
                    continue
                except Exception as exc:  # 兜底
                    failed_subsystems.add(sub)
                    await hub.broadcast(
                        run_id,
                        {
                            "event": "error",
                            "level": "error",
                            "msg": f"{sub}: 未知异常 {exc!r}",
                        },
                    )
                    continue

                if case is None:
                    continue

                # 2) 核对器派发 + 跑
                try:
                    checker = CheckerFactory.create_checker(sub)
                except KeyError:
                    failed_subsystems.add(sub)
                    continue

                # 把当前 run 的 runs_dir 显式传给核对器，
                # 避免 checker 内部的 DEFAULT_RUNS_DIR（模块级 import 时捕获）与本 run 不一致
                checker.runs_dir = runs_dir

                # 注入 run_id 给核对器（与 spec §2.2 / checker.run 一致）
                case["__run_id__"] = run_id

                # 跑核对（emit_hit 内部已保证幂等）
                hits = await asyncio.to_thread(checker.run, case)
                for h in hits:
                    hits_total += 1
                    await hub.broadcast(run_id, {"event": "hit", **h})

        # running → done / partial_fail
        next_status = (
            RunStatus.PARTIAL_FAIL if failed_subsystems else RunStatus.DONE
        )
        sm.transition(RunStatus.RUNNING, next_status)
        state["status"] = next_status.value
        state["finished_at"] = datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        )
        state["hits_total"] = hits_total
        state["failed_subsystems"] = sorted(failed_subsystems)
        _write_json(state_path, state)
        await hub.broadcast(
            run_id,
            {
                "event": "status",
                "status": next_status.value,
                "hits_total": hits_total,
                "failed_subsystems": sorted(failed_subsystems),
            },
        )
    except Exception as exc:
        logger.exception("run coroutine crashed: %s", exc)
        try:
            sm.transition(RunStatus.RUNNING, RunStatus.PARTIAL_FAIL)
            state["status"] = RunStatus.PARTIAL_FAIL.value
            state["finished_at"] = datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            )
            _write_json(state_path, state)
        except Exception:
            pass
        await hub.broadcast(
            run_id,
            {"event": "error", "level": "error", "msg": f"run crashed: {exc!r}"},
        )


# ---------------------------------------------------------------------------
# WebSocket Hub：进程内 fan-out（asyncio.Queue per subscriber）
# ---------------------------------------------------------------------------


class WebSocketHub:
    """进程内 WebSocket 订阅 hub

    每个 run_id 维护一组 asyncio.Queue；
    每个 WS 客户端在 connect() 时拿到一个队列，disconnect() 时清理。

    T27 会替换为通用 EventBus；本任务保证 WS 收消息可达 + 心跳稳定。
    """

    def __init__(self) -> None:
        # run_id -> set[asyncio.Queue]
        self._subs: Dict[str, Set[asyncio.Queue]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, run_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=512)
        async with self._lock:
            self._subs.setdefault(run_id, set()).add(q)
        return q

    async def unsubscribe(self, run_id: str, q: asyncio.Queue) -> None:
        async with self._lock:
            subs = self._subs.get(run_id)
            if subs and q in subs:
                subs.remove(q)
            if subs is not None and not subs:
                self._subs.pop(run_id, None)

    async def broadcast(self, run_id: str, message: Dict[str, Any]) -> None:
        async with self._lock:
            subs = list(self._subs.get(run_id, ()))
        for q in subs:
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                # 满则丢一条；不阻塞核对
                pass

    async def drain_history(self, run_id: str) -> List[Dict[str, Any]]:
        """回放 runs/<run_id>/hits/*.jsonl 已落盘的历史命中"""
        runs_dir = _global_runs_dir()
        hits_dir = runs_dir / run_id / "hits"
        if not hits_dir.exists():
            return []
        out: List[Dict[str, Any]] = []
        for path in sorted(hits_dir.glob("*.jsonl")):
            try:
                with path.open("r", encoding="utf-8") as fp:
                    for line in fp:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            out.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
            except OSError:
                continue
        return out


def _global_runs_dir() -> Path:
    """从当前环境变量取 runs_dir（用于 drain_history）"""
    return Path(os.environ.get("RUNS_DIR", "./runs")).resolve()


# 在 FastAPI app 启动时初始化 hub（lifespan 中赋值给 app.state.ws_hub）
# 注：lifespan 由 main.py 实现；此处声明 hub 类，便于 routers 引用
__all__ = [
    "router",
    "WebSocketHub",
    "_run_check_coroutine",
    "_new_run_id",
]


# ---------------------------------------------------------------------------
# WebSocket 路由
# ---------------------------------------------------------------------------


@router.websocket("/ws/{run_id}")
async def ws_check(websocket: WebSocket, run_id: str) -> None:
    """实时命中流（spec.md §6 参考地基）+ ping/pong 心跳（30s）"""
    await websocket.accept()
    hub: WebSocketHub = websocket.app.state.ws_hub
    queue = await hub.subscribe(run_id)

    # 先回放历史命中（前端重连场景）
    try:
        history = await hub.drain_history(run_id)
        for hit in history:
            await websocket.send_json({"event": "hit", **hit})
    except Exception:
        pass

    async def receiver() -> None:
        """客户端消息：仅处理 ping；其它忽略"""
        try:
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_text("pong")
        except WebSocketDisconnect:
            return
        except Exception:
            return

    async def sender() -> None:
        last_ping = time.monotonic()
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=5.0)
                    await websocket.send_json(item)
                except asyncio.TimeoutError:
                    # 30s 心跳：客户端 ping；服务端主动发 ping 让客户端回 pong
                    now = time.monotonic()
                    if now - last_ping >= 30.0:
                        try:
                            await websocket.send_text("ping")
                        except Exception:
                            return
                        last_ping = now
        except WebSocketDisconnect:
            return
        except Exception:
            return

    recv_task = asyncio.create_task(receiver())
    send_task = asyncio.create_task(sender())
    try:
        done, pending = await asyncio.wait(
            {recv_task, send_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
    finally:
        await hub.unsubscribe(run_id, queue)
        try:
            await websocket.close()
        except Exception:
            pass
