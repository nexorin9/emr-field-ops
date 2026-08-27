"""tests.test_emit — EventBus 单测（T27）

覆盖：
  - 单订阅者收到事件
  - 多订阅者 fan-out
  - 跨 run_id 隔离
  - 同步 emit_hit 从 worker thread 投递
  - close(run_id) 触发所有订阅者 StopAsyncIteration
  - aclose() 单订阅者关闭不影响其他订阅者
  - 并发 100 emit 不丢失
  - 跨线程 10 × 10 emit 不丢失
  - 模块级单例 get_event_bus / reset_event_bus
"""

from __future__ import annotations

import asyncio
import threading
from typing import List

import pytest

from emr_field_ops.emit import (
    EventBus,
    Subscriber,
    get_event_bus,
    reset_event_bus,
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture
def bus() -> EventBus:
    """每个测试一个独立 EventBus（不污染单例）"""
    return EventBus()


@pytest.fixture(autouse=True)
def _reset_default_bus():
    """每个测试后重置模块级单例"""
    reset_event_bus()
    yield
    reset_event_bus()


# ---------------------------------------------------------------------------
# 基础：单订阅者 + fan-out
# ---------------------------------------------------------------------------


async def test_emit_to_single_subscriber(bus: EventBus):
    """单订阅者收到 emit_hit 推送的事件"""
    sub = await bus.subscribe("run-1")
    bus.emit_hit("run-1", {"event": "hit", "case_id": "DA00000000001"})
    item = await asyncio.wait_for(sub.__anext__(), timeout=1.0)
    assert item == {"event": "hit", "case_id": "DA00000000001"}
    await sub.aclose()


async def test_emit_fanout_to_multiple_subscribers(bus: EventBus):
    """单 emit → 2 个订阅者都收到（fan-out 语义）"""
    sub1 = await bus.subscribe("run-1")
    sub2 = await bus.subscribe("run-1")
    bus.emit_hit("run-1", {"event": "hit", "case_id": "DA00000000001"})
    item1 = await asyncio.wait_for(sub1.__anext__(), timeout=1.0)
    item2 = await asyncio.wait_for(sub2.__anext__(), timeout=1.0)
    assert item1 == {"event": "hit", "case_id": "DA00000000001"}
    assert item2 == {"event": "hit", "case_id": "DA00000000001"}
    await sub1.aclose()
    await sub2.aclose()


async def test_emit_async_iteration_pattern(bus: EventBus):
    """async for 写法可正确消费事件"""
    sub = await bus.subscribe("run-1")
    bus.emit_hit("run-1", {"event": "hit", "n": 1})
    bus.emit_hit("run-1", {"event": "hit", "n": 2})

    received: List[dict] = []
    async for hit in sub:
        received.append(hit)
        if len(received) == 2:
            break
    assert [h["n"] for h in received] == [1, 2]
    assert sub.closed is False


# ---------------------------------------------------------------------------
# 跨 run_id 隔离
# ---------------------------------------------------------------------------


async def test_cross_run_isolation(bus: EventBus):
    """不同 run 的事件互不投递"""
    sub_a = await bus.subscribe("run-A")
    sub_b = await bus.subscribe("run-B")
    bus.emit_hit("run-A", {"event": "hit", "from": "A"})
    bus.emit_hit("run-B", {"event": "hit", "from": "B"})

    item_a = await asyncio.wait_for(sub_a.__anext__(), timeout=1.0)
    item_b = await asyncio.wait_for(sub_b.__anext__(), timeout=1.0)
    assert item_a["from"] == "A"
    assert item_b["from"] == "B"
    await sub_a.aclose()
    await sub_b.aclose()


async def test_emit_to_run_without_subscribers_is_noop(bus: EventBus):
    """emit 到无订阅者的 run → 静默 no-op（不抛错）"""
    # 没创建任何订阅者
    bus.emit_hit("nonexistent", {"event": "hit"})  # 不抛
    await asyncio.sleep(0.01)
    assert bus.subscriber_count() == 0


# ---------------------------------------------------------------------------
# 关闭 / 取消订阅
# ---------------------------------------------------------------------------


async def test_close_run_signals_all_subscribers(bus: EventBus):
    """close(run_id) → 所有订阅者下次 __anext__() 抛 StopAsyncIteration"""
    sub1 = await bus.subscribe("run-1")
    sub2 = await bus.subscribe("run-1")
    bus.close("run-1")

    with pytest.raises(StopAsyncIteration):
        await sub1.__anext__()
    with pytest.raises(StopAsyncIteration):
        await sub2.__anext__()

    assert sub1.closed is True
    assert sub2.closed is True
    assert bus.subscriber_count() == 0


async def test_aclose_single_subscriber_does_not_affect_others(bus: EventBus):
    """aclose 单订阅者不影响同 run 的其他订阅者"""
    sub1 = await bus.subscribe("run-1")
    sub2 = await bus.subscribe("run-1")
    await sub1.aclose()

    with pytest.raises(StopAsyncIteration):
        await sub1.__anext__()

    # sub2 仍能接收
    bus.emit_hit("run-1", {"event": "hit", "from": "after-close"})
    item = await asyncio.wait_for(sub2.__anext__(), timeout=1.0)
    assert item["from"] == "after-close"
    await sub2.aclose()


async def test_emit_after_close_does_not_reach_subscriber(bus: EventBus):
    """close 之后 emit 不再投递（队列已被清理）"""
    sub = await bus.subscribe("run-1")
    bus.close("run-1")
    with pytest.raises(StopAsyncIteration):
        await sub.__anext__()

    # close 后 emit 是 no-op（subscriber_count=0）
    bus.emit_hit("run-1", {"event": "hit"})
    assert bus.subscriber_count("run-1") == 0


async def test_close_empty_run_is_noop(bus: EventBus):
    """close 不存在的 run → 静默 no-op"""
    bus.close("nonexistent")  # 不抛


async def test_subscribe_after_close_works(bus: EventBus):
    """close 后再 subscribe 同一 run → 新订阅者正常工作"""
    sub1 = await bus.subscribe("run-1")
    bus.close("run-1")
    with pytest.raises(StopAsyncIteration):
        await sub1.__anext__()

    sub2 = await bus.subscribe("run-1")
    bus.emit_hit("run-1", {"event": "hit", "from": "new-sub"})
    item = await asyncio.wait_for(sub2.__anext__(), timeout=1.0)
    assert item["from"] == "new-sub"
    await sub2.aclose()


# ---------------------------------------------------------------------------
# 内省
# ---------------------------------------------------------------------------


async def test_subscriber_count_tracks_subscriptions(bus: EventBus):
    """subscriber_count 准确反映订阅关系"""
    assert bus.subscriber_count() == 0
    sub1 = await bus.subscribe("run-1")
    assert bus.subscriber_count() == 1
    assert bus.subscriber_count("run-1") == 1
    sub2 = await bus.subscribe("run-1")
    sub3 = await bus.subscribe("run-2")
    assert bus.subscriber_count() == 3
    assert bus.subscriber_count("run-1") == 2
    assert bus.subscriber_count("run-2") == 1

    await sub1.aclose()
    assert bus.subscriber_count() == 2
    assert bus.subscriber_count("run-1") == 1
    await sub2.aclose()
    await sub3.aclose()
    assert bus.subscriber_count() == 0


async def test_active_runs_lists_runs_with_subscribers(bus: EventBus):
    """active_runs 返回当前有订阅者的 run_id"""
    assert bus.active_runs() == []
    sub1 = await bus.subscribe("run-1")
    sub2 = await bus.subscribe("run-2")
    sub3 = await bus.subscribe("run-1")
    assert set(bus.active_runs()) == {"run-1", "run-2"}

    await sub1.aclose()
    assert set(bus.active_runs()) == {"run-1", "run-2"}  # 还有 sub3
    await sub3.aclose()
    assert set(bus.active_runs()) == {"run-2"}
    await sub2.aclose()
    assert bus.active_runs() == []


# ---------------------------------------------------------------------------
# 并发：100 emit 不丢失
# ---------------------------------------------------------------------------


async def test_100_sequential_emits_no_loss(bus: EventBus):
    """loop 线程内 100 个顺序 emit 全部到达订阅者"""
    sub = await bus.subscribe("run-1")
    for i in range(100):
        bus.emit_hit("run-1", {"event": "hit", "n": i})

    received: List[dict] = []
    async def consume() -> None:
        async for hit in sub:
            received.append(hit)
            if len(received) == 100:
                await sub.aclose()
                break
    await asyncio.wait_for(consume(), timeout=3.0)

    assert len(received) == 100
    n_values = sorted(item["n"] for item in received)
    assert n_values == list(range(100))


async def test_concurrent_threads_emit_no_loss(bus: EventBus):
    """10 个 worker thread 各 emit 10 条 → 订阅者收到全部 100 条"""
    sub = await bus.subscribe("run-1")

    def worker(start_n: int) -> None:
        for i in range(10):
            bus.emit_hit("run-1", {"event": "hit", "n": start_n + i})

    threads = [threading.Thread(target=worker, args=(t * 10,)) for t in range(10)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    received: List[dict] = []
    async def consume() -> None:
        async for hit in sub:
            received.append(hit)
            if len(received) >= 100:
                await sub.aclose()
                break
    await asyncio.wait_for(consume(), timeout=3.0)

    assert len(received) == 100
    n_values = sorted(item["n"] for item in received)
    assert n_values == list(range(100))


async def test_concurrent_threads_multi_subscribers_no_loss(bus: EventBus):
    """10 worker thread × 2 订阅者 → 每个订阅者都收到 100 条"""
    sub1 = await bus.subscribe("run-1")
    sub2 = await bus.subscribe("run-1")

    def worker(start_n: int) -> None:
        for i in range(10):
            bus.emit_hit("run-1", {"event": "hit", "n": start_n + i})

    threads = [threading.Thread(target=worker, args=(t * 10,)) for t in range(10)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    async def drain(sub: Subscriber) -> List[dict]:
        out: List[dict] = []
        async for hit in sub:
            out.append(hit)
            if len(out) >= 100:
                await sub.aclose()
                break
        return out

    r1, r2 = await asyncio.wait_for(
        asyncio.gather(drain(sub1), drain(sub2)), timeout=3.0
    )
    assert len(r1) == 100
    assert len(r2) == 100
    assert sorted(h["n"] for h in r1) == sorted(h["n"] for h in r2) == list(range(100))


# ---------------------------------------------------------------------------
# 边界
# ---------------------------------------------------------------------------


async def test_emit_before_any_subscribe_is_safe(bus: EventBus):
    """未订阅时 emit 不抛错（loop 尚未捕获）"""
    bus.emit_hit("run-1", {"event": "hit"})
    await asyncio.sleep(0.01)
    assert bus.subscriber_count() == 0


async def test_emit_after_all_unsubscribed_is_safe(bus: EventBus):
    """所有订阅者关闭后再 emit 不抛错（subscriber_count=0 走快速路径）"""
    sub = await bus.subscribe("run-1")
    await sub.aclose()
    bus.emit_hit("run-1", {"event": "hit"})
    assert bus.subscriber_count() == 0


async def test_queue_full_drops_overflow(bus: EventBus):
    """Queue 满时丢弃新事件，不阻塞 emit_hit

    queue_maxsize 默认 512；超过 512 时新事件被丢；订阅者下次
    __anext__() 拿到的不是溢出事件。
    """
    sub = await bus.subscribe("run-1")
    # 灌入 > maxsize 的事件（不消费）
    for i in range(600):
        bus.emit_hit("run-1", {"event": "hit", "n": i})
    # 等待 loop 处理 call_soon_threadsafe
    await asyncio.sleep(0.1)

    # 收到的数量 ≤ maxsize
    received: List[dict] = []
    async def consume() -> None:
        async for hit in sub:
            received.append(hit)
            # 让出循环让更多事件入队
            if len(received) >= 512:
                await sub.aclose()
                break
    await asyncio.wait_for(consume(), timeout=2.0)
    assert len(received) <= 512
    # n 应该是连号的（最旧优先丢弃）
    ns = sorted(h["n"] for h in received)
    assert ns == list(range(len(received)))


# ---------------------------------------------------------------------------
# 模块级单例
# ---------------------------------------------------------------------------


def test_module_singleton_returns_same_instance():
    """get_event_bus 在未重置前返回同一实例"""
    bus1 = get_event_bus()
    bus2 = get_event_bus()
    assert bus1 is bus2


def test_module_singleton_reset_creates_new_instance():
    """reset_event_bus 后 get_event_bus 返回新实例"""
    bus1 = get_event_bus()
    reset_event_bus()
    bus2 = get_event_bus()
    assert bus1 is not bus2


def test_module_singleton_thread_safe():
    """多线程并发 get_event_bus 只创建一个实例"""
    reset_event_bus()
    instances: List[EventBus] = []
    lock = threading.Lock()

    def get_bus() -> None:
        b = get_event_bus()
        with lock:
            instances.append(b)

    threads = [threading.Thread(target=get_bus) for _ in range(20)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert len(instances) == 20
    first = instances[0]
    assert all(b is first for b in instances)
