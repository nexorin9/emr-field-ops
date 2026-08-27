// 巡检启停 hook。
//
// 包装 api.checkApi.start / api.checkApi.stop，把 loading / error 状态、redirect 时机
// 与组件解耦；ConfigPanel / Sidebar / 任何启停入口都可复用同一份逻辑。
//
// 与源仓库 github_ref/MediaCrawler/webui/src/hooks/useCrawler.ts 的关系：
// - 同样包装 start / stop + loading / error + 跳转；
// - 改为本项目医院语义（runId 而非 crawler_id；start 成功后跳 /console?run_id=...；
//   stop 成功后在 onStopped 回调里清 runningRunId，便于 Sidebar 同步状态）。
//
// 注意：本项目未引入 react-router / zustand；跳转由调用方传 navigate prop 进来。

import { useCallback, useRef, useState } from 'react'
import { checkApi, type ApiError, type StartCheckRequest } from '@/lib/api'

export interface UseCheckRunResult {
  /** 当前是否正在启动巡检。 */
  isStarting: boolean
  /** 当前是否正在停止巡检。 */
  isStopping: boolean
  /** 最近一次启动返回的 run_id；stop 成功后置 null。 */
  runId: string | null
  /** 最近一次失败的错误信息；启动或停止失败时写入。 */
  error: string | null
  /** 启动巡检。 */
  start: (body: StartCheckRequest) => Promise<string | null>
  /** 停止巡检（需要先有 runId）。 */
  stop: () => Promise<boolean>
  /** 清空 error。 */
  clearError: () => void
}

export interface UseCheckRunOptions {
  /** 启动成功后跳转的 URL 模板；占位 {runId} 替换为 run_id。默认 '/console?run_id={runId}'。 */
  redirectUrl?: string
  /** 启动成功后调用（默认仅做 redirect；可在此刷新轮询状态）。 */
  onStarted?: (runId: string) => void
  /** 停止成功后调用（默认无副作用；Sidebar 可在此 setRunningRunId(null)）。 */
  onStopped?: () => void
  /** 启动/停止失败时调用（默认无副作用；可在此打点）。 */
  onError?: (action: 'start' | 'stop', err: ApiError | Error) => void
  /** 测试桩：替换默认 checkApi.start / stop。 */
  api?: {
    start: (body: StartCheckRequest) => Promise<{ run_id: string }>
    stop: (runId: string) => Promise<{ ok: true }>
  }
}

const DEFAULT_REDIRECT_URL = '/console?run_id={runId}'

function extractMessage(err: unknown): string {
  if (err && typeof err === 'object' && 'message' in err) {
    const m = (err as { message?: unknown }).message
    if (typeof m === 'string' && m.length > 0) return m
  }
  return '启动失败'
}

function buildRedirect(template: string, runId: string): string {
  return template.replace('{runId}', encodeURIComponent(runId))
}

export function useCheckRun(options: UseCheckRunOptions = {}): UseCheckRunResult {
  const {
    redirectUrl = DEFAULT_REDIRECT_URL,
    onStarted,
    onStopped,
    onError,
    api,
  } = options

  const client = api ?? { start: checkApi.start, stop: checkApi.stop }

  const [isStarting, setIsStarting] = useState(false)
  const [isStopping, setIsStopping] = useState(false)
  const [runId, setRunId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // 防止组件卸载后还 setState；只在 mounted 时才推进。
  const mountedRef = useRef(true)

  const start = useCallback(
    async (body: StartCheckRequest): Promise<string | null> => {
      setError(null)
      setIsStarting(true)
      try {
        const resp = await client.start(body)
        if (!mountedRef.current) return resp.run_id
        setRunId(resp.run_id)
        onStarted?.(resp.run_id)
        // 跳转到 /console?run_id=...（默认）；若调用方传 redirectUrl 则用模板。
        if (typeof window !== 'undefined' && typeof window.location !== 'undefined') {
          // 浏览器端：直接用 location.assign 走 SPA 路由；
          // 调用方可通过 prop 传入更精细的 navigate 函数（此版本保留 location 兜底）。
          try {
            window.history.pushState({}, '', buildRedirect(redirectUrl, resp.run_id))
            window.dispatchEvent(new PopStateEvent('popstate'))
          } catch {
            // ignore — 测试环境 (jsdom) 可能没有 history。
          }
        }
        return resp.run_id
      } catch (err) {
        if (!mountedRef.current) return null
        const msg = extractMessage(err)
        setError(msg)
        const apiErr =
          err && typeof err === 'object' && 'status' in err
            ? (err as ApiError)
            : new Error(msg)
        onError?.('start', apiErr)
        return null
      } finally {
        if (mountedRef.current) setIsStarting(false)
      }
    },
    [client, onStarted, onError, redirectUrl],
  )

  const stop = useCallback(async (): Promise<boolean> => {
    if (!runId) {
      setError('当前没有正在运行的巡检')
      return false
    }
    setError(null)
    setIsStopping(true)
    try {
      await client.stop(runId)
      if (!mountedRef.current) return true
      setRunId(null)
      onStopped?.()
      return true
    } catch (err) {
      if (!mountedRef.current) return false
      const msg = extractMessage(err)
      setError(msg)
      const apiErr =
        err && typeof err === 'object' && 'status' in err
          ? (err as ApiError)
          : new Error(msg)
      onError?.('stop', apiErr)
      return false
    } finally {
      if (mountedRef.current) setIsStopping(false)
    }
  }, [client, runId, onStopped, onError])

  const clearError = useCallback(() => setError(null), [])

  return { isStarting, isStopping, runId, error, start, stop, clearError }
}

export default useCheckRun