// 整改工单 hook。
//
// 包装 api.ticketsApi.confirm / reject / exportTickets，把 loading / error / 回调
// 与组件解耦；FileCard / Sidebar / 任何工单入口都可复用同一份逻辑。
//
// 与源仓库 github_ref/MediaCrawler/webui/src/hooks/useCrawler.ts 的关系：
// - 同样 mutationFn + onSuccess / onError 模式；
// - 本项目医院语义：confirm 写入 ticket_id、reject 走 ticket_id、export 走 run_id。
//
// 关键约束（spec §4 状态由后端状态机推进，不允许越级）：
// - confirm 必须传 run_id + case_id + items[] + department；
// - reject 必须传 ticket_id；
// - export 必须传 run_id + format；
// 本 hook 不绕过这些约束，所有错误透传给上层。

import { useCallback, useRef, useState } from 'react'
import { ticketsApi, type ApiError, type HitEvent, type TicketItem } from '@/lib/api'

export interface UseTicketsResult {
  /** confirm 操作是否在进行。 */
  isConfirming: boolean
  /** reject 操作是否在进行。 */
  isRejecting: boolean
  /** export 操作是否在进行。 */
  isExporting: boolean
  /** 最近一次 confirm 成功返回的 ticket_id。 */
  lastTicketId: string | null
  /** 最近一次 export 成功返回的下载链接（csv / json）。 */
  lastDownloadUrls: { csv?: string; json?: string } | null
  /** 最近一次失败的错误信息。 */
  error: string | null
  /** 把当前命中的 hits 聚合成 TicketItem[] 并调 confirm。 */
  confirm: (params: {
    run_id: string
    case_id: string
    department?: string
    hits: HitEvent[]
  }) => Promise<string | null>
  /** 拒绝工单。 */
  reject: (ticketId: string, reason?: string) => Promise<boolean>
  /** 导出工单。 */
  exportTickets: (runId: string, format?: 'csv' | 'json' | 'all') => Promise<{ csv?: string; json?: string } | null>
  /** 清空 error。 */
  clearError: () => void
}

export interface UseTicketsOptions {
  /** confirm 成功回调。 */
  onConfirmed?: (ticketId: string, caseId: string) => void
  /** reject 成功回调。 */
  onRejected?: (ticketId: string) => void
  /** export 成功回调。 */
  onExported?: (runId: string, urls: { csv?: string; json?: string }) => void
  /** 失败回调。 */
  onError?: (action: 'confirm' | 'reject' | 'export', err: ApiError | Error) => void
  /** 测试桩：替换默认 ticketsApi。 */
  api?: {
    confirm: (ticket: {
      run_id: string
      case_id: string
      items: TicketItem[]
      department?: string
      owner_doctor_id?: string
    }) => Promise<{ ticket_id: string }>
    reject: (ticketId: string, reason?: string) => Promise<{ ok: true }>
    exportTickets: (runId: string, format?: 'csv' | 'json' | 'all') => Promise<{
      download_urls: { csv?: string; json?: string }
    }>
  }
}

function extractMessage(err: unknown): string {
  if (err && typeof err === 'object' && 'message' in err) {
    const m = (err as { message?: unknown }).message
    if (typeof m === 'string' && m.length > 0) return m
  }
  return '工单操作失败'
}

function hitsToTicketItems(hits: HitEvent[]): TicketItem[] {
  return hits.map((h) => ({
    field: h.field,
    diff_type: h.diff_type,
    severity: h.severity,
    rule_id: h.rule_id,
    actual: h.actual,
    expected: h.expected,
  }))
}

export function useTickets(options: UseTicketsOptions = {}): UseTicketsResult {
  const { onConfirmed, onRejected, onExported, onError, api } = options
  const client = api ?? ticketsApi

  const [isConfirming, setIsConfirming] = useState(false)
  const [isRejecting, setIsRejecting] = useState(false)
  const [isExporting, setIsExporting] = useState(false)
  const [lastTicketId, setLastTicketId] = useState<string | null>(null)
  const [lastDownloadUrls, setLastDownloadUrls] = useState<{ csv?: string; json?: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const mountedRef = useRef(true)

  const confirm = useCallback(
    async (params: {
      run_id: string
      case_id: string
      department?: string
      hits: HitEvent[]
    }): Promise<string | null> => {
      setError(null)
      setIsConfirming(true)
      try {
        const items = hitsToTicketItems(params.hits)
        const resp = await client.confirm({
          run_id: params.run_id,
          case_id: params.case_id,
          items,
          department: params.department,
        })
        if (!mountedRef.current) return resp.ticket_id
        setLastTicketId(resp.ticket_id)
        onConfirmed?.(resp.ticket_id, params.case_id)
        return resp.ticket_id
      } catch (err) {
        if (!mountedRef.current) return null
        const msg = extractMessage(err)
        setError(msg)
        const apiErr =
          err && typeof err === 'object' && 'status' in err
            ? (err as ApiError)
            : new Error(msg)
        onError?.('confirm', apiErr)
        return null
      } finally {
        if (mountedRef.current) setIsConfirming(false)
      }
    },
    [client, onConfirmed, onError],
  )

  const reject = useCallback(
    async (ticketId: string, reason?: string): Promise<boolean> => {
      setError(null)
      setIsRejecting(true)
      try {
        await client.reject(ticketId, reason)
        if (!mountedRef.current) return true
        onRejected?.(ticketId)
        return true
      } catch (err) {
        if (!mountedRef.current) return false
        const msg = extractMessage(err)
        setError(msg)
        const apiErr =
          err && typeof err === 'object' && 'status' in err
            ? (err as ApiError)
            : new Error(msg)
        onError?.('reject', apiErr)
        return false
      } finally {
        if (mountedRef.current) setIsRejecting(false)
      }
    },
    [client, onRejected, onError],
  )

  const exportTickets = useCallback(
    async (runId: string, format: 'csv' | 'json' | 'all' = 'all') => {
      setError(null)
      setIsExporting(true)
      try {
        const resp = await client.exportTickets(runId, format)
        if (!mountedRef.current) return resp.download_urls
        setLastDownloadUrls(resp.download_urls)
        onExported?.(runId, resp.download_urls)
        return resp.download_urls
      } catch (err) {
        if (!mountedRef.current) return null
        const msg = extractMessage(err)
        setError(msg)
        const apiErr =
          err && typeof err === 'object' && 'status' in err
            ? (err as ApiError)
            : new Error(msg)
        onError?.('export', apiErr)
        return null
      } finally {
        if (mountedRef.current) setIsExporting(false)
      }
    },
    [client, onExported, onError],
  )

  const clearError = useCallback(() => setError(null), [])

  return {
    isConfirming,
    isRejecting,
    isExporting,
    lastTicketId,
    lastDownloadUrls,
    error,
    confirm,
    reject,
    exportTickets,
    clearError,
  }
}

export default useTickets