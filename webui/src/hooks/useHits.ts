// 命中清单拉取 hook。
//
// 从 /api/hits/{run_id} 拿 subsystem 摘要；从 /api/hits/{run_id}/{subsystem} 拿明细。
// 按 subsystem 分组缓存 + 自动 refetch（默认 5s 间隔，可配）。
// 命中事件用于 DataExplorer / Terminal 离线回放等场景。
//
// 与源仓库 github_ref/MediaCrawler/webui/src/hooks/useCrawler.ts 的关系：
// - 同样按 queryKey + queryFn 缓存；本实现改为 useState + useEffect + AbortController，
//   不引入 react-query；
// - 拆分 groupBySubsystem 函数（spec §3 事件按子系统归类）。

import { useCallback, useEffect, useRef, useState } from 'react'
import { hitsApi, type HitEvent } from '@/lib/api'

export interface SubsystemSummary {
  subsystem: string
  line_count: number
  bytes: number
}

export interface HitsGroup {
  /** 按 subsystem 索引的明细行。 */
  bySubsystem: Record<string, HitEvent[]>
  /** 按 subsystem 索引的元信息（line_count / bytes）。 */
  summaries: SubsystemSummary[]
  /** 跨子系统汇总命中行数。 */
  totalLines: number
}

export interface UseHitsResult {
  groups: HitsGroup
  loading: boolean
  error: string | null
  /** 手动触发一次重新拉取（清缓存后 fetch）。 */
  refresh: () => void
  /** 暂停/恢复自动 refetch。 */
  setPaused: (paused: boolean) => void
  /** 仅拉取单个 subsystem 明细；通常由 useEffect 自动调度。 */
  loadSubsystem: (subsystem: string) => Promise<HitEvent[]>
}

export interface UseHitsOptions {
  /** 自动 refetch 间隔（毫秒）；0 / 负值 = 不自动 refetch。默认 5000。 */
  intervalMs?: number
  /** runId 切换时是否清空旧缓存；默认 true。 */
  resetOnRunChange?: boolean
  /** 测试桩：替换默认 hitsApi.list / hitsApi.bySubsystem。 */
  api?: {
    list: (runId: string) => Promise<{ subsystems: SubsystemSummary[] }>
    bySubsystem: (runId: string, subsystem: string) => Promise<{ lines: HitEvent[] }>
  }
}

const DEFAULT_INTERVAL_MS = 5000

function emptyGroup(): HitsGroup {
  return { bySubsystem: {}, summaries: [], totalLines: 0 }
}

function aggregate(summaries: SubsystemSummary[], bySubsystem: Record<string, HitEvent[]>): HitsGroup {
  const totalLines = summaries.reduce((acc, s) => acc + s.line_count, 0)
  return { bySubsystem, summaries, totalLines }
}

function extractMessage(err: unknown): string {
  if (err && typeof err === 'object' && 'message' in err) {
    const m = (err as { message?: unknown }).message
    if (typeof m === 'string' && m.length > 0) return m
  }
  return '拉取失败'
}

export function useHits(runId: string | null | undefined, options: UseHitsOptions = {}): UseHitsResult {
  const { intervalMs = DEFAULT_INTERVAL_MS, resetOnRunChange = true, api } = options
  const client = api ?? { list: hitsApi.list, bySubsystem: hitsApi.bySubsystem }

  const [groups, setGroups] = useState<HitsGroup>(emptyGroup())
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [paused, setPaused] = useState(false)
  const mountedRef = useRef(true)
  // 子系统明细加载态：记录哪些 subsystem 已经拉过/正在拉。
  const subsystemLoadedRef = useRef<Set<string>>(new Set())

  const loadSubsystem = useCallback(
    async (subsystem: string): Promise<HitEvent[]> => {
      if (!runId) return []
      const resp = await client.bySubsystem(runId, subsystem)
      return resp.lines ?? []
    },
    [runId, client],
  )

  const fetchAll = useCallback(
    async (signal?: AbortSignal) => {
      if (!runId) {
        setGroups(emptyGroup())
        return
      }
      if (signal?.aborted || !mountedRef.current) return
      setLoading(true)
      setError(null)
      try {
        const listResp = await client.list(runId)
        if (signal?.aborted || !mountedRef.current) return
        const summaries = listResp.subsystems ?? []
        // 拉取每个 subsystem 明细（保留已加载的缓存）。
        const bySubsystem: Record<string, HitEvent[]> = {}
        await Promise.all(
          summaries.map(async (s) => {
            try {
              bySubsystem[s.subsystem] = await loadSubsystem(s.subsystem)
              subsystemLoadedRef.current.add(s.subsystem)
            } catch (e) {
              bySubsystem[s.subsystem] = []
              // 不阻断；上层 UI 仍能展示 summaries 与 line_count。
              // eslint-disable-next-line no-console
              console.warn('[useHits] subsystem detail failed', s.subsystem, e)
            }
          }),
        )
        if (signal?.aborted || !mountedRef.current) return
        setGroups(aggregate(summaries, bySubsystem))
      } catch (err) {
        if (signal?.aborted || !mountedRef.current) return
        setError(extractMessage(err))
      } finally {
        if (mountedRef.current) setLoading(false)
      }
    },
    [runId, client, loadSubsystem],
  )

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  // runId 变化时清缓存。
  useEffect(() => {
    if (resetOnRunChange) {
      subsystemLoadedRef.current = new Set()
      setGroups(emptyGroup())
      setError(null)
    }
  }, [runId, resetOnRunChange])

  // 主轮询 effect。
  useEffect(() => {
    if (!runId) return
    if (paused) return
    const ctrl = new AbortController()
    void fetchAll(ctrl.signal)
    if (intervalMs > 0) {
      const timer = window.setInterval(() => {
        void fetchAll(ctrl.signal)
      }, intervalMs)
      return () => {
        ctrl.abort()
        window.clearInterval(timer)
      }
    }
    return () => {
      ctrl.abort()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, paused, intervalMs])

  const refresh = useCallback(() => {
    subsystemLoadedRef.current = new Set()
    void fetchAll()
  }, [fetchAll])

  return { groups, loading, error, refresh, setPaused, loadSubsystem }
}

export default useHits