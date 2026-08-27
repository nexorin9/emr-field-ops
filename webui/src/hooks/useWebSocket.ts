// 浏览器端 WebSocket Hook：包 ping/pong 心跳 + 断连指数退避重连。
//
// 设计目标（spec §3 工作闭环 + §4 实时命中流稳定性）：
// - 30s 主动 ping 一次；服务端回 pong 不入消息队列。
// - 断连后 5s 自动重连；连不上就指数退避（5s / 10s / 20s / 40s / 80s），最多 5 次后抛错。
// - onopen 重置重连计数。
// - ws.onclose setTimeout(connect, delay) 触发下一次连接。
// - 模块级单例状态只在单连接场景使用；多组件各自实例，互不耦合。
//
// 与源仓库 github_ref/MediaCrawler/webui/src/hooks/useWebSocket.ts 的关系：
// - 同样 30s 心跳 + 断连重连；本实现改为 hook 函数返回值模式（useState messages / status / send），
//   不引入 zustand store，便于在测试中用 vi.fn() 完全桩掉 WebSocket。

import { useEffect, useRef, useState, useCallback } from 'react'

export type WsStatus = 'idle' | 'connecting' | 'open' | 'closed' | 'error'

export interface WsMessage<T = unknown> {
  raw: string
  data: T
  receivedAt: number
}

export interface UseWebSocketOptions {
  /** 最大重连次数；超过抛错（默认 5）。 */
  maxRetries?: number
  /** 首次重连延迟（毫秒；默认 5000）。后续按 2^n 指数退避。 */
  initialRetryDelayMs?: number
  /** 主动 ping 间隔（毫秒；默认 30000）。 */
  pingIntervalMs?: number
  /** 是否启用 ping/pong（默认 true）。 */
  heartbeat?: boolean
}

export interface UseWebSocketReturn<T = unknown> {
  messages: WsMessage<T>[]
  status: WsStatus
  send: (payload: string | object) => void
  /** 手动触发重连（重置退避计数）。 */
  reconnect: () => void
}

const DEFAULT_MAX_RETRIES = 5
const DEFAULT_INITIAL_RETRY_DELAY_MS = 5000
const DEFAULT_PING_INTERVAL_MS = 30000

function nextDelay(prev: number): number {
  // 简单指数退避，封顶 80s。
  return Math.min(prev * 2, 80_000)
}

function safeJsonParse<T>(raw: string): T | null {
  try {
    return JSON.parse(raw) as T
  } catch {
    return null
  }
}

/**
 * 通用 WebSocket hook。订阅 URL 后在状态/消息流变化时自动重渲染。
 * 卸载时清理心跳 + 关闭 socket + 清掉挂起的重连 timer。
 */
export function useWebSocket<T = unknown>(
  url: string | null,
  options: UseWebSocketOptions = {},
): UseWebSocketReturn<T> {
  const {
    maxRetries = DEFAULT_MAX_RETRIES,
    initialRetryDelayMs = DEFAULT_INITIAL_RETRY_DELAY_MS,
    pingIntervalMs = DEFAULT_PING_INTERVAL_MS,
    heartbeat = true,
  } = options

  const [messages, setMessages] = useState<WsMessage<T>[]>([])
  const [status, setStatus] = useState<WsStatus>('idle')

  const wsRef = useRef<WebSocket | null>(null)
  const retryCountRef = useRef(0)
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pingTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const reconnectRequestedRef = useRef(false)
  const closedByUserRef = useRef(false)
  const retryDelayRef = useRef(initialRetryDelayMs)

  const clearTimers = useCallback(() => {
    if (retryTimerRef.current !== null) {
      clearTimeout(retryTimerRef.current)
      retryTimerRef.current = null
    }
    if (pingTimerRef.current !== null) {
      clearInterval(pingTimerRef.current)
      pingTimerRef.current = null
    }
  }, [])

  const closeSocket = useCallback(() => {
    closedByUserRef.current = true
    clearTimers()
    if (wsRef.current) {
      try {
        wsRef.current.close()
      } catch {
        // ignore
      }
      wsRef.current = null
    }
  }, [clearTimers])

  const connect = useCallback(() => {
    if (!url) {
      setStatus('idle')
      return
    }
    if (closedByUserRef.current) return
    if (wsRef.current && (wsRef.current.readyState === WebSocket.OPEN || wsRef.current.readyState === WebSocket.CONNECTING)) {
      return
    }

    setStatus('connecting')
    let ws: WebSocket
    try {
      ws = new WebSocket(url)
    } catch {
      setStatus('error')
      scheduleReconnect()
      return
    }
    wsRef.current = ws

    ws.onopen = () => {
      if (wsRef.current !== ws) return
      setStatus('open')
      retryCountRef.current = 0
      retryDelayRef.current = initialRetryDelayMs
      if (heartbeat) {
        clearTimers()
        pingTimerRef.current = setInterval(() => {
          if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
            try {
              wsRef.current.send('ping')
            } catch {
              // ignore send failure; onclose will handle reconnect
            }
          }
        }, pingIntervalMs)
      }
    }

    ws.onmessage = (event) => {
      if (wsRef.current !== ws) return
      const raw = typeof event.data === 'string' ? event.data : ''
      if (raw === 'ping') {
        try {
          ws.send('pong')
        } catch {
          // ignore
        }
        return
      }
      if (raw === 'pong') return
      const parsed = safeJsonParse<T>(raw)
      // 解析失败时仍保留 raw，让 Terminal 显示原始字符串便于排查。
      const data = (parsed ?? (raw as unknown)) as T
      setMessages((prev) => [...prev, { raw, data, receivedAt: Date.now() }])
    }

    ws.onerror = () => {
      if (wsRef.current !== ws) return
      setStatus('error')
    }

    ws.onclose = () => {
      if (wsRef.current !== ws) return
      wsRef.current = null
      setStatus('closed')
      scheduleReconnect()
    }
  }, [url, heartbeat, pingIntervalMs, initialRetryDelayMs, clearTimers])

  const scheduleReconnect = useCallback(() => {
    if (closedByUserRef.current) return
    if (retryCountRef.current >= maxRetries) {
      setStatus('error')
      // 重连次数耗尽：保留 status=error 给上层观察，不再发起新连接。
      return
    }
    retryCountRef.current += 1
    const delay = retryDelayRef.current
    retryDelayRef.current = nextDelay(delay)
    retryTimerRef.current = setTimeout(() => {
      retryTimerRef.current = null
      connect()
    }, delay)
  }, [maxRetries, connect])

  const send = useCallback((payload: string | object) => {
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
    try {
      ws.send(typeof payload === 'string' ? payload : JSON.stringify(payload))
      return true
    } catch {
      return false
    }
  }, [])

  const reconnect = useCallback(() => {
    retryCountRef.current = 0
    retryDelayRef.current = initialRetryDelayMs
    reconnectRequestedRef.current = true
    closedByUserRef.current = false
    closeSocket()
    closedByUserRef.current = false
    // 重新发起连接
    retryTimerRef.current = setTimeout(() => {
      retryTimerRef.current = null
      connect()
    }, 0)
  }, [closeSocket, connect, initialRetryDelayMs])

  // 每次 url 变化都重新连接。
  useEffect(() => {
    closedByUserRef.current = false
    retryCountRef.current = 0
    retryDelayRef.current = initialRetryDelayMs
    setMessages([])
    clearTimers()
    if (wsRef.current) {
      try {
        wsRef.current.close()
      } catch {
        // ignore
      }
      wsRef.current = null
    }
    if (url) {
      connect()
    } else {
      setStatus('idle')
    }
    return () => {
      closedByUserRef.current = true
      clearTimers()
      if (wsRef.current) {
        try {
          wsRef.current.close()
        } catch {
          // ignore
        }
        wsRef.current = null
      }
    }
  }, [url, connect, clearTimers, initialRetryDelayMs])

  return { messages, status, send, reconnect }
}

export default useWebSocket