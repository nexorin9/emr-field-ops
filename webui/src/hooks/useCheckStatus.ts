// 巡检状态轮询 hook。
//
// 通过 /api/check/status/{run_id} 定时拉取后端 run 状态，便于 Sidebar 状态徽章实时显示。
// 与 webui/src/lib/api.ts 的 checkApi.getStatus 对接；runId 为空时返回 idle，不发起请求。
//
// 不引入 zustand / react-query（项目未依赖），用 useEffect + setInterval + AbortController 实现。
// 错误状态通过 lastError state 暴露，便于 Sidebar 显示红色徽章。

import { useEffect, useRef, useState } from 'react'
import { checkApi, type CheckStatus, type RunConfig } from '@/lib/api'

export interface UseCheckStatusResult {
  status: CheckStatus | 'idle'
  runConfig: RunConfig | null
  lastError: string | null
  /** 手动重新拉取一次。 */
  refresh: () => void
  /** 暂停/恢复轮询。 */
  setPaused: (paused: boolean) => void
}

const DEFAULT_INTERVAL_MS = 2000

export interface UseCheckStatusOptions {
  /** 轮询间隔（毫秒）；默认 2000。 */
  intervalMs?: number
  /** runId 为空时是否启用轮询；默认 false（直接返回 idle）。 */
  pollWhenEmpty?: boolean
  /** 测试桩：替换默认 checkApi.getStatus。 */
  api?: {
    getStatus: (runId: string) => Promise<RunConfig>
  }
}

export function useCheckStatus(
  runId: string | null | undefined,
  options: UseCheckStatusOptions = {},
): UseCheckStatusResult {
  const { intervalMs = DEFAULT_INTERVAL_MS, pollWhenEmpty = false, api } = options
  const client = api ?? { getStatus: checkApi.getStatus }
  const [status, setStatus] = useState<CheckStatus | 'idle'>('idle')
  const [runConfig, setRunConfig] = useState<RunConfig | null>(null)
  const [lastError, setLastError] = useState<string | null>(null)
  const [paused, setPaused] = useState(false)
  const abortedRef = useRef(false)

  const fetchOnce = async (signal?: AbortSignal) => {
    if (!runId) {
      setStatus('idle')
      setRunConfig(null)
      return
    }
    try {
      const cfg = await client.getStatus(runId)
      if (signal?.aborted || abortedRef.current) return
      setRunConfig(cfg)
      setStatus(cfg.status)
      setLastError(null)
    } catch (e) {
      if (signal?.aborted || abortedRef.current) return
      const msg = e && typeof e === 'object' && 'message' in e ? String((e as { message?: unknown }).message) : 'unknown'
      setLastError(msg)
      setStatus('error')
    }
  }

  useEffect(() => {
    abortedRef.current = false
    if (!runId && !pollWhenEmpty) {
      setStatus('idle')
      setRunConfig(null)
      setLastError(null)
      return
    }
    if (paused) return
    const ctrl = new AbortController()
    fetchOnce(ctrl.signal)
    const timer = window.setInterval(() => {
      fetchOnce(ctrl.signal)
    }, intervalMs)
    return () => {
      ctrl.abort()
      window.clearInterval(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, intervalMs, paused, pollWhenEmpty])

  // 卸载标记
  useEffect(() => {
    return () => {
      abortedRef.current = true
    }
  }, [])

  return {
    status,
    runConfig,
    lastError,
    refresh: () => {
      void fetchOnce()
    },
    setPaused,
  }
}

export default useCheckStatus
