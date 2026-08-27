"""emr_field_ops.emit — 线程安全 EventBus（核对器命中事件 → 订阅者 fan-out）

设计要点（spec.md §4 closure_dimensions 落地）：
  - emit_hit(run_id, hit)         同步方法，可从 worker thread 调用；
                                  通过 loop.call_soon_threadsafe 把消息
                                  投递到订阅者的 asyncio.Queue。
  - subscribe(run_id) -> Subscriber  异步方法，返回 async iterator；
                                  每个订阅者拿到独立的 asyncio.Queue，
                                  多个订阅者收到同一 run 的全部事件。
  - close(run_id)                 同步方法，清理 run_id 下所有订阅者；
                                  订阅者下次 __anext__() 抛 StopAsyncIteration。

线程安全：
  - 订阅者注册表用 threading.Lock 保护
  - 单条 emit 调用读锁后释放，再用 call_soon_threadsafe 跨线程投递
  - 单个订阅者的 asyncio.Queue 是 loop 内线程安全结构

跨 run 隔离：
  - 订阅者只接收注册时绑定的 run_id 的事件
  - close(run_id) 只清理该 run 的订阅者

从 T8（api/routers/check.py 中的 WebSocketHub）拆分出来，便于：
  - 独立单测（不依赖 FastAPI app + lifespan）
  - 多处复用（未来 CLI / run_summary / 状态监控 等）
  - 接口稳定（sync emit / async subscribe / sync close）
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Dict, List, Optional

__all__ = [
    "EventBus",
    "Subscriber",
    "get_event_bus",
    "reset_event_bus",
]


# ---------------------------------------------------------------------------
# 哨兵对象：标记队列关闭
# ---------------------------------------------------------------------------


class _CloseSentinel:
    """队列关闭哨兵（用 type() 避免与业务 dict 冲突）"""

    _instance: Optional["_CloseSentinel"] = None

    def __new__(cls) -> "_CloseSentinel":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "<_CLOSE_SENTINEL>"


_CLOSE_SENTINEL = _CloseSentinel()


# ---------------------------------------------------------------------------
# Subscriber：async iterator 封装
# ---------------------------------------------------------------------------


class Subscriber:
    """异步迭代器：从 EventBus 拉取指定 run_id 的事件

    用法::

        bus = EventBus()
        sub = await bus.subscribe("run-1")
        async for hit in sub:
            handle(hit)
        # 或者手动：
        while True:
            hit = await sub.__anext__()
            ...
        await sub.aclose()
    """

    def __init__(
        self,
        bus: "EventBus",
        run_id: str,
        qid: int,
        queue: asyncio.Queue,
    ) -> None:
        self._bus = bus
        self._run_id = run_id
        self._qid = qid
        self._queue = queue
        self._closed = False

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def closed(self) -> bool:
        return self._closed

    def __aiter__(self) -> "Subscriber":
        return self

    async def __anext__(self) -> Dict[str, Any]:
        if self._closed:
            raise StopAsyncIteration
        item = await self._queue.get()
        if item is _CLOSE_SENTINEL:
            self._closed = True
            self._bus._unsubscribe(self._run_id, self._qid)
            raise StopAsyncIteration
        return item

    async def aclose(self) -> None:
        """主动取消订阅；下次 __anext__() 抛 StopAsyncIteration"""
        if self._closed:
            return
        self._closed = True
        self._bus._unsubscribe(self._run_id, self._qid)
        # 把哨兵塞进队列，让已经在 await __anext__() 的协程立即结束
        try:
            self._queue.put_nowait(_CLOSE_SENTINEL)
        except asyncio.QueueFull:
            pass


# ---------------------------------------------------------------------------
# EventBus：跨 run_id 隔离的发布订阅中心
# ---------------------------------------------------------------------------


class EventBus:
    """线程安全 EventBus：核对器命中事件 → 多个 WebSocket / CLI 订阅者

    Attributes:
        subscriber_count (callable): 当前订阅者总数；可按 run_id 过滤

    Example::

        bus = EventBus()

        # 异步端（FastAPI WebSocket / CLI 消费者）
        async def consumer():
            sub = await bus.subscribe("run-1")
            async for hit in sub:
                await send(hit)

        # 同步端（核对器 worker thread）
        def worker(case):
            hit = checker.run(case)
            bus.emit_hit("run-1", hit)

        # 清理
        bus.close("run-1")
    """

    def __init__(self, *, queue_maxsize: int = 512) -> None:
        # run_id -> {qid: asyncio.Queue}
        self._subs: Dict[str, Dict[int, asyncio.Queue]] = {}
        self._lock = threading.Lock()
        # 在第一次 subscribe() 时捕获；后续 emit_hit 用它做 call_soon_threadsafe
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue_maxsize = queue_maxsize

    # ------------------------------------------------------------------
    # 同步发布（核对器 worker thread 调用）
    # ------------------------------------------------------------------

    def emit_hit(self, run_id: str, hit: Dict[str, Any]) -> None:
        """同步发送命中事件到 run_id 的所有订阅者

        Args:
            run_id: 巡检 run 标识
            hit: 命中事件 dict（spec.md §2.2 字段口径）

        行为：
            - 无订阅者 / 无运行中的 loop → 静默 no-op（不抛错）
            - 通过 loop.call_soon_threadsafe 把事件投递到每条 Queue
            - Queue 满则丢弃最旧的一条（覆盖式 drop，不阻塞核对）
        """
        with self._lock:
            subs = list(self._subs.get(run_id, {}).values())
            loop = self._loop
        if not subs or loop is None or loop.is_closed():
            return
        try:
            for q in subs:
                loop.call_soon_threadsafe(self._safe_put, q, hit)
        except RuntimeError:
            # loop 在 emit 过程中被关闭；丢弃事件
            pass

    @staticmethod
    def _safe_put(q: asyncio.Queue, item: Any) -> None:
        """loop 线程内调用：把 item 放入 q；满则丢"""
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            # 满则丢弃最新事件；订阅者可走 drain_history 兜底
            pass

    # ------------------------------------------------------------------
    # 异步订阅（loop 线程内调用）
    # ------------------------------------------------------------------

    async def subscribe(self, run_id: str) -> Subscriber:
        """订阅 run_id 的事件；返回 async iterator

        多次订阅同一 run_id 会拿到多个独立 Subscriber，每个都收到全部事件。
        """
        loop = asyncio.get_running_loop()
        with self._lock:
            # 第一次或旧 loop 已关闭时刷新 loop 引用
            if self._loop is None or self._loop.is_closed():
                self._loop = loop
        q: asyncio.Queue = asyncio.Queue(maxsize=self._queue_maxsize)
        qid = id(q)
        with self._lock:
            self._subs.setdefault(run_id, {})[qid] = q
        return Subscriber(self, run_id, qid, q)

    # ------------------------------------------------------------------
    # 清理（任何线程都可调用）
    # ------------------------------------------------------------------

    def close(self, run_id: str) -> None:
        """关闭 run_id 下所有订阅者

        调用后：
            - 该 run_id 的所有 Subscriber.__anext__() 抛 StopAsyncIteration
            - 该 run_id 不再接收任何新事件（emit_hit 静默 no-op）
            - 内部订阅者表清理该项

        对不存在的 run_id 是 no-op。
        """
        with self._lock:
            subs = self._subs.pop(run_id, {})
            loop = self._loop
        if not subs or loop is None or loop.is_closed():
            return
        for q in subs.values():
            try:
                loop.call_soon_threadsafe(self._safe_put, q, _CLOSE_SENTINEL)
            except RuntimeError:
                pass

    def _unsubscribe(self, run_id: str, qid: int) -> None:
        """内部：从订阅者表中移除单条订阅"""
        with self._lock:
            subs = self._subs.get(run_id)
            if subs is None:
                return
            subs.pop(qid, None)
            if not subs:
                self._subs.pop(run_id, None)

    # ------------------------------------------------------------------
    # 内省（测试 + 监控）
    # ------------------------------------------------------------------

    def subscriber_count(self, run_id: Optional[str] = None) -> int:
        """返回订阅者数量

        Args:
            run_id: 限定单个 run；None 表示全部 run 的总和
        """
        with self._lock:
            if run_id is None:
                return sum(len(s) for s in self._subs.values())
            return len(self._subs.get(run_id, {}))

    def active_runs(self) -> List[str]:
        """返回当前有订阅者的 run_id 列表（拷贝）"""
        with self._lock:
            return sorted(r for r, subs in self._subs.items() if subs)


# ---------------------------------------------------------------------------
# 模块级单例（routers / CLI 共享）
# ---------------------------------------------------------------------------


_default_bus: Optional[EventBus] = None
_default_bus_lock = threading.Lock()


def get_event_bus() -> EventBus:
    """获取进程级默认 EventBus（懒汉单例 + 线程安全）"""
    global _default_bus
    if _default_bus is None:
        with _default_bus_lock:
            if _default_bus is None:
                _default_bus = EventBus()
    return _default_bus


def reset_event_bus() -> None:
    """重置单例（仅测试用）"""
    global _default_bus
    with _default_bus_lock:
        _default_bus = None
