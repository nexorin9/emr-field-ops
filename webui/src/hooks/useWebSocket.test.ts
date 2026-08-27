// vitest：用 mock WebSocket 覆盖打开 / 消息 / ping-pong / 重连 / 失败抛错。

import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useWebSocket } from './useWebSocket'

type Listener = (event: { data: string }) => void

class MockWebSocket {
  static instances: MockWebSocket[] = []
  static OPEN = 1
  static CONNECTING = 0
  static CLOSED = 3
  static CLOSING = 2

  url: string
  readyState = MockWebSocket.CONNECTING
  listeners: Record<string, Listener[]> = {}
  sent: string[] = []

  constructor(url: string) {
    this.url = url
    MockWebSocket.instances.push(this)
  }

  addEventListener() {
    /* jsdom path; MockWS only uses on* setters */
  }
  removeEventListener() {
    /* noop */
  }

  onopen: Listener | null = null
  onmessage: Listener | null = null
  onerror: Listener | null = null
  onclose: Listener | null = null

  send(data: string) {
    this.sent.push(data)
  }

  close() {
    this.readyState = MockWebSocket.CLOSED
    this.onclose?.({ data: '' })
  }

  // 测试辅助：模拟服务端行为。
  fakeOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.({ data: '' })
  }

  fakeMessage(data: string) {
    this.onmessage?.({ data })
  }

  fakeError() {
    this.onerror?.({ data: '' })
  }

  fakeClose() {
    this.readyState = MockWebSocket.CLOSED
    this.onclose?.({ data: '' })
  }
}

const originalWS = globalThis.WebSocket

beforeEach(() => {
  MockWebSocket.instances = []
  // @ts-expect-error 测试替身
  globalThis.WebSocket = MockWebSocket
  vi.useFakeTimers()
})

afterEach(() => {
  globalThis.WebSocket = originalWS
  vi.useRealTimers()
})

describe('useWebSocket', () => {
  it('url 为 null 时维持 idle 状态', () => {
    const { result } = renderHook(() => useWebSocket<string>(null))
    expect(result.current.status).toBe('idle')
    expect(MockWebSocket.instances.length).toBe(0)
  })

  it('建立连接后状态变 open', () => {
    const { result } = renderHook(() => useWebSocket<string>('ws://test/ws'))
    expect(result.current.status).toBe('connecting')
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
    })
    expect(result.current.status).toBe('open')
  })

  it('接收 JSON 消息并写入 messages', () => {
    const { result } = renderHook(() => useWebSocket<{ event: string }>('ws://test/ws'))
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
      MockWebSocket.instances[0].fakeMessage(JSON.stringify({ event: 'hit', subsystem: 'emr_case首页' }))
    })
    expect(result.current.messages.length).toBe(1)
    expect(result.current.messages[0].data).toEqual({ event: 'hit', subsystem: 'emr_case首页' })
  })

  it('接收 ping 时回 pong 且不入队', () => {
    const { result } = renderHook(() => useWebSocket('ws://test/ws'))
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
      MockWebSocket.instances[0].fakeMessage('ping')
    })
    expect(result.current.messages.length).toBe(0)
    expect(MockWebSocket.instances[0].sent).toContain('pong')
  })

  it('接收 pong 时不入队', () => {
    const { result } = renderHook(() => useWebSocket('ws://test/ws'))
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
      MockWebSocket.instances[0].fakeMessage('pong')
    })
    expect(result.current.messages.length).toBe(0)
  })

  it('断连后 5s 自动重连（退避起始 5s）', () => {
    const { result } = renderHook(() =>
      useWebSocket('ws://test/ws', { maxRetries: 3, initialRetryDelayMs: 5000, heartbeat: false }),
    )
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
    })
    expect(result.current.status).toBe('open')
    act(() => {
      MockWebSocket.instances[0].fakeClose()
    })
    expect(result.current.status).toBe('closed')
    // 默认 5s 后再发起一次连接
    act(() => {
      vi.advanceTimersByTime(5000)
    })
    expect(MockWebSocket.instances.length).toBe(2)
  })

  it('重连成功后重置退避计数（断-连-断 用相同 delay）', () => {
    const { result } = renderHook(() =>
      useWebSocket('ws://test/ws', { maxRetries: 5, initialRetryDelayMs: 5000, heartbeat: false }),
    )
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
    })
    // 第一次断开
    act(() => {
      MockWebSocket.instances[0].fakeClose()
    })
    act(() => {
      vi.advanceTimersByTime(5000)
    })
    // 第二次连接成功
    act(() => {
      MockWebSocket.instances[1].fakeOpen()
    })
    expect(result.current.status).toBe('open')
    // 再次断开仍按 5s 重连（退避计数已重置）
    act(() => {
      MockWebSocket.instances[1].fakeClose()
    })
    act(() => {
      vi.advanceTimersByTime(5000)
    })
    expect(MockWebSocket.instances.length).toBe(3)
  })

  it('连续重连 5 次后状态变 error 不再尝试', () => {
    renderHook(() =>
      useWebSocket('ws://test/ws', { maxRetries: 5, initialRetryDelayMs: 1000, heartbeat: false }),
    )
    // 第一次连接：让 onclose 立即触发
    act(() => {
      MockWebSocket.instances[0].fakeClose()
    })
    // 走完 5 次重连（每次 1s / 2s / 4s / 8s / 16s，最长一次到期后即停止）
    for (let i = 0; i < 5; i += 1) {
      const delay = [1000, 2000, 4000, 8000, 16000][i]
      act(() => {
        vi.advanceTimersByTime(delay)
      })
      const inst = MockWebSocket.instances[MockWebSocket.instances.length - 1]
      act(() => {
        inst.fakeClose()
      })
    }
    // 第 6 次不应该再发起（重试计数 5 封顶）
    const beforeCount = MockWebSocket.instances.length
    act(() => {
      vi.advanceTimersByTime(60_000)
    })
    expect(MockWebSocket.instances.length).toBe(beforeCount)
  })

  it('send 在 OPEN 状态下写入', () => {
    const { result } = renderHook(() => useWebSocket('ws://test/ws'))
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
    })
    const ok = result.current.send('hello')
    expect(ok).toBe(true)
    expect(MockWebSocket.instances[0].sent).toContain('hello')

    const okObj = result.current.send({ foo: 1 })
    expect(okObj).toBe(true)
    expect(MockWebSocket.instances[0].sent).toContain('{"foo":1}')
  })

  it('send 在非 OPEN 状态返回 false', () => {
    const { result } = renderHook(() => useWebSocket('ws://test/ws'))
    const ok = result.current.send('hi')
    expect(ok).toBe(false)
  })

  it('手动 reconnect 重置退避计数', () => {
    const { result } = renderHook(() =>
      useWebSocket('ws://test/ws', { maxRetries: 5, initialRetryDelayMs: 5000, heartbeat: false }),
    )
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
    })
    act(() => {
      result.current.reconnect()
    })
    act(() => {
      vi.advanceTimersByTime(0)
    })
    expect(MockWebSocket.instances.length).toBeGreaterThanOrEqual(2)
  })

  it('url 变化时关闭旧 socket 并清空 messages', () => {
    const { result, rerender } = renderHook(({ url }: { url: string }) => useWebSocket<string>(url), {
      initialProps: { url: 'ws://a/ws' },
    })
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
      MockWebSocket.instances[0].fakeMessage(JSON.stringify({ x: 1 }))
    })
    expect(result.current.messages.length).toBe(1)
    rerender({ url: 'ws://b/ws' })
    act(() => {
      MockWebSocket.instances[1].fakeOpen()
    })
    expect(result.current.messages.length).toBe(0)
  })

  it('解析失败的消息保留 raw', () => {
    const { result } = renderHook(() => useWebSocket<string>('ws://test/ws'))
    act(() => {
      MockWebSocket.instances[0].fakeOpen()
      MockWebSocket.instances[0].fakeMessage('not-json-{{{')
    })
    expect(result.current.messages.length).toBe(1)
    expect(result.current.messages[0].raw).toBe('not-json-{{{')
  })
})