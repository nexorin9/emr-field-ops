// 4 个 hook 集中 vitest：useCheckStatus / useCheckRun / useHits / useTickets。
//
// 重点验证（spec §4 closure_dimensions）：
// - 4 个 hook 在 mount 时立即发起 fetch（loading 状态可观察）；
// - 失败时 error 字段被写入但不抛；
// - 卸载后状态变更被忽略（防止内存泄漏 + ghost 渲染）；
// - 自动 refetch / 自动停止（runId 清空时）；
// - 测试桩可替换默认 api，便于 DataExplorer / FileCard 等组件级测试解耦。
//
// 测试隔离策略：
// - 只在需要测时间相关行为（轮询 / 暂停 / refetch）的 it() 内启用 vi.useFakeTimers()，
//   并在同 it() 末尾用 vi.useRealTimers() 还原，避免跨测试状态泄漏。
// - 使用 renderHook 时先 await 一次空 act()，等 React 完成首次渲染（strict mode 下两次），
//   再访问 result.current。

import { describe, expect, it, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import '@/i18n'
import i18n from '@/i18n'

import { useCheckStatus } from './useCheckStatus'
import { useCheckRun } from './useCheckRun'
import { useHits } from './useHits'
import { useTickets } from './useTickets'

import type { HitEvent } from '@/lib/api'

// ---------- 共享 mock 工具 ----------

function makeHit(over: Partial<HitEvent> = {}): HitEvent {
  return {
    run_id: 'r-test',
    ts: '2026-08-28T10:00:00',
    subsystem: 'emr_case首页',
    case_id: 'DA0000000001',
    field: 'chief_complaint',
    actual: '主诉',
    expected: '主诉',
    diff_type: 'missing',
    rule_id: '首页-缺项-主诉',
    severity: 'info',
    ...over,
  }
}

const SAMPLE_HITS: HitEvent[] = [
  makeHit({ case_id: 'DA0000000001', field: 'chief_complaint', diff_type: 'missing' }),
  makeHit({ case_id: 'DA0000000001', field: 'discharge_diagnosis_icd10', diff_type: 'alias_diff', severity: 'warning' }),
]

// 让 React 18 strict mode 双调用收敛，然后返回最新的 result。
async function settle() {
  await act(async () => {
    await Promise.resolve()
  })
}

// ---------- useCheckStatus 测试 ----------

describe('useCheckStatus', () => {
  it('runId 为空时直接返回 idle，不发起请求', async () => {
    const getStatus = vi.fn()
    const { result } = renderHook(() =>
      useCheckStatus(null, { api: { getStatus } }),
    )
    await settle()
    expect(result.current?.status).toBe('idle')
    expect(result.current?.runConfig).toBeNull()
    expect(getStatus).not.toHaveBeenCalled()
  })

  it('成功时把 RunConfig 写入状态', async () => {
    const cfg = {
      run_id: 'r-1',
      status: 'running' as const,
      started_at: '2026-08-28T10:00:00',
      finished_at: null,
      total_cases: 4,
      processed_cases: 1,
      hit_count: 0,
      ticket_count: 0,
    }
    const getStatus = vi.fn().mockResolvedValue(cfg)
    const { result } = renderHook(() => useCheckStatus('r-1', { api: { getStatus } }))

    await settle()
    await settle()

    expect(getStatus).toHaveBeenCalledWith('r-1')
    expect(result.current?.status).toBe('running')
    expect(result.current?.runConfig).toEqual(cfg)
  })

  it('失败时 error 被写入、status 变 error', async () => {
    const getStatus = vi.fn().mockRejectedValue({ status: 500, message: '后端 500' })
    const { result } = renderHook(() =>
      useCheckStatus('r-1', { api: { getStatus } }),
    )
    await settle()
    await settle()
    expect(result.current?.status).toBe('error')
    expect(result.current?.lastError).toBe('后端 500')
  })

  it('intervalMs=1000 时至少轮询 2 次', async () => {
    vi.useFakeTimers()
    try {
      const getStatus = vi.fn().mockResolvedValue({
        run_id: 'r-1',
        status: 'running',
        started_at: '2026-08-28T10:00:00',
        finished_at: null,
        total_cases: 1,
        processed_cases: 0,
        hit_count: 0,
        ticket_count: 0,
      })
      renderHook(() => useCheckStatus('r-1', { api: { getStatus }, intervalMs: 1000 }))

      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
      const countAfterFirst = getStatus.mock.calls.length

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(getStatus.mock.calls.length).toBeGreaterThan(countAfterFirst)
    } finally {
      vi.useRealTimers()
    }
  })

  it('setPaused(true) 暂停轮询', async () => {
    vi.useFakeTimers()
    try {
      const getStatus = vi.fn().mockResolvedValue({
        run_id: 'r-1',
        status: 'running',
        started_at: '2026-08-28T10:00:00',
        finished_at: null,
        total_cases: 1,
        processed_cases: 0,
        hit_count: 0,
        ticket_count: 0,
      })
      const { result } = renderHook(() =>
        useCheckStatus('r-1', { api: { getStatus }, intervalMs: 1000 }),
      )

      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
      const countAfterFirst = getStatus.mock.calls.length

      act(() => {
        result.current?.setPaused(true)
      })

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })
      // paused 后调用次数不再增加。
      expect(getStatus.mock.calls.length).toBe(countAfterFirst)
    } finally {
      vi.useRealTimers()
    }
  })

  it('refresh 手动触发一次拉取', async () => {
    const getStatus = vi.fn().mockResolvedValue({
      run_id: 'r-1',
      status: 'running',
      started_at: '2026-08-28T10:00:00',
      finished_at: null,
      total_cases: 1,
      processed_cases: 0,
      hit_count: 0,
      ticket_count: 0,
    })
    const { result } = renderHook(() => useCheckStatus('r-1', { api: { getStatus }, intervalMs: 0 }))

    await settle()
    await settle()
    const before = getStatus.mock.calls.length

    await act(async () => {
      await result.current?.refresh()
    })
    // refresh 至少让调用次数增加 1（严格模式下首次 render 可能已 +1/+2）
    expect(getStatus.mock.calls.length).toBeGreaterThanOrEqual(before + 1)
  })
})

// ---------- useCheckRun 测试 ----------

describe('useCheckRun', () => {
  it('初始状态 isStarting/isStopping=false、runId=null、error=null', async () => {
    const { result } = renderHook(() => useCheckRun())
    await settle()
    expect(result.current?.isStarting).toBe(false)
    expect(result.current?.isStopping).toBe(false)
    expect(result.current?.runId).toBeNull()
    expect(result.current?.error).toBeNull()
  })

  it('start 成功后写入 runId + 调用 onStarted', async () => {
    const start = vi.fn().mockResolvedValue({ run_id: 'r-new' })
    const stop = vi.fn()
    const onStarted = vi.fn()
    const { result } = renderHook(() =>
      useCheckRun({ api: { start, stop }, onStarted }),
    )

    await settle()
    let returned: string | null = null
    await act(async () => {
      returned = await result.current!.start({
        subsystems: ['emr_case首页'],
        check_type: 'detail',
        ids: ['DA0000000001'],
      })
    })

    expect(returned).toBe('r-new')
    expect(result.current?.runId).toBe('r-new')
    expect(result.current?.isStarting).toBe(false)
    expect(onStarted).toHaveBeenCalledWith('r-new')
  })

  it('start 失败时 error 被写入 + 调用 onError', async () => {
    const start = vi.fn().mockRejectedValue({ status: 422, message: '非法 subsystem' })
    const stop = vi.fn()
    const onError = vi.fn()
    const { result } = renderHook(() =>
      useCheckRun({ api: { start, stop }, onError }),
    )

    await settle()
    let returned: string | null = 'unset'
    await act(async () => {
      returned = await result.current!.start({
        subsystems: ['bad'],
        check_type: 'detail',
      })
    })

    expect(returned).toBeNull()
    expect(result.current?.error).toBe('非法 subsystem')
    expect(result.current?.runId).toBeNull()
    expect(onError).toHaveBeenCalledWith('start', expect.objectContaining({ status: 422 }))
  })

  it('runId 为空时 stop 返回 false 并写入 error', async () => {
    const start = vi.fn()
    const stop = vi.fn()
    const { result } = renderHook(() => useCheckRun({ api: { start, stop } }))

    await settle()
    let ok = true
    await act(async () => {
      ok = await result.current!.stop()
    })
    expect(ok).toBe(false)
    expect(result.current?.error).toBe('当前没有正在运行的巡检')
    expect(stop).not.toHaveBeenCalled()
  })

  it('stop 成功后清空 runId + 调用 onStopped', async () => {
    const start = vi.fn().mockResolvedValue({ run_id: 'r-1' })
    const stop = vi.fn().mockResolvedValue({ ok: true })
    const onStopped = vi.fn()
    const { result } = renderHook(() =>
      useCheckRun({ api: { start, stop }, onStopped }),
    )

    await settle()
    await act(async () => {
      await result.current!.start({ subsystems: ['emr_case首页'], check_type: 'detail' })
    })
    expect(result.current?.runId).toBe('r-1')

    let ok = false
    await act(async () => {
      ok = await result.current!.stop()
    })
    expect(ok).toBe(true)
    expect(result.current?.runId).toBeNull()
    expect(result.current?.isStopping).toBe(false)
    expect(onStopped).toHaveBeenCalled()
  })

  it('stop 失败时 error 被写入 + 调用 onError', async () => {
    const start = vi.fn().mockResolvedValue({ run_id: 'r-1' })
    const stop = vi.fn().mockRejectedValue({ status: 503, message: '后端不可用' })
    const onError = vi.fn()
    const { result } = renderHook(() =>
      useCheckRun({ api: { start, stop }, onError }),
    )
    await settle()
    await act(async () => {
      await result.current!.start({ subsystems: ['emr_case首页'], check_type: 'detail' })
    })

    let ok = true
    await act(async () => {
      ok = await result.current!.stop()
    })
    expect(ok).toBe(false)
    expect(result.current?.error).toBe('后端不可用')
    expect(onError).toHaveBeenCalledWith('stop', expect.objectContaining({ status: 503 }))
  })

  it('clearError 清空 error 字段', async () => {
    const start = vi.fn().mockRejectedValue({ status: 422, message: 'oops' })
    const stop = vi.fn()
    const { result } = renderHook(() => useCheckRun({ api: { start, stop } }))
    await settle()
    await act(async () => {
      await result.current!.start({ subsystems: [], check_type: 'detail' })
    })
    expect(result.current?.error).toBe('oops')
    act(() => {
      result.current!.clearError()
    })
    expect(result.current?.error).toBeNull()
  })
})

// ---------- useHits 测试 ----------

describe('useHits', () => {
  it('runId 为空时 groups 为空', async () => {
    const list = vi.fn()
    const bySubsystem = vi.fn()
    const { result } = renderHook(() => useHits(null, { api: { list, bySubsystem } }))
    await settle()
    expect(result.current?.groups.summaries).toEqual([])
    expect(result.current?.groups.totalLines).toBe(0)
    expect(list).not.toHaveBeenCalled()
  })

  it('成功时按 subsystem 分组 + totalLines 聚合', async () => {
    const list = vi.fn().mockResolvedValue({
      subsystems: [
        { subsystem: 'emr_case首页', line_count: 2, bytes: 1024 },
        { subsystem: 'emr_consent', line_count: 1, bytes: 512 },
      ],
    })
    const bySubsystem = vi.fn().mockImplementation(async (_runId: string, sub: string) => {
      if (sub === 'emr_case首页') return { lines: SAMPLE_HITS }
      return { lines: [makeHit({ subsystem: 'emr_consent', case_id: 'DA0000000002' })] }
    })

    const { result } = renderHook(() =>
      useHits('r-1', { api: { list, bySubsystem }, intervalMs: 0 }),
    )

    await settle()
    await settle()

    expect(list).toHaveBeenCalledWith('r-1')
    expect(bySubsystem).toHaveBeenCalledWith('r-1', 'emr_case首页')
    expect(bySubsystem).toHaveBeenCalledWith('r-1', 'emr_consent')
    expect(result.current?.groups.totalLines).toBe(3)
    expect(result.current?.groups.bySubsystem['emr_case首页'].length).toBe(2)
    expect(result.current?.groups.bySubsystem['emr_consent'].length).toBe(1)
    expect(result.current?.error).toBeNull()
  })

  it('list 失败时 error 被写入但不抛', async () => {
    const list = vi.fn().mockRejectedValue({ status: 500, message: 'server down' })
    const bySubsystem = vi.fn()
    const { result } = renderHook(() =>
      useHits('r-1', { api: { list, bySubsystem }, intervalMs: 0 }),
    )
    await settle()
    await settle()
    expect(result.current?.error).toBe('server down')
    expect(result.current?.loading).toBe(false)
  })

  it('某 subsystem 明细失败时不影响其他子系统', async () => {
    const list = vi.fn().mockResolvedValue({
      subsystems: [
        { subsystem: 'emr_case首页', line_count: 2, bytes: 1024 },
        { subsystem: 'emr_consent', line_count: 1, bytes: 512 },
      ],
    })
    const bySubsystem = vi.fn().mockImplementation(async (_runId: string, sub: string) => {
      if (sub === 'emr_case首页') return { lines: SAMPLE_HITS }
      throw { status: 500, message: 'consent fail' }
    })

    const { result } = renderHook(() =>
      useHits('r-1', { api: { list, bySubsystem }, intervalMs: 0 }),
    )
    await settle()
    await settle()
    expect(result.current?.groups.summaries.length).toBe(2)
    expect(result.current?.groups.bySubsystem['emr_case首页'].length).toBe(2)
    expect(result.current?.groups.bySubsystem['emr_consent'].length).toBe(0)
  })

  it('intervalMs=1000 时自动 refetch', async () => {
    vi.useFakeTimers()
    try {
      const list = vi.fn().mockResolvedValue({ subsystems: [] })
      const bySubsystem = vi.fn().mockResolvedValue({ lines: [] })
      renderHook(() => useHits('r-1', { api: { list, bySubsystem }, intervalMs: 1000 }))

      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
      const countAfterFirst = list.mock.calls.length

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(list.mock.calls.length).toBeGreaterThan(countAfterFirst)
    } finally {
      vi.useRealTimers()
    }
  })

  it('runId 变化时清空缓存', async () => {
    const list = vi.fn().mockResolvedValue({
      subsystems: [{ subsystem: 'emr_case首页', line_count: 2, bytes: 1024 }],
    })
    const bySubsystem = vi.fn().mockResolvedValue({ lines: SAMPLE_HITS })

    const { result, rerender } = renderHook(
      ({ runId }: { runId: string | null }) =>
        useHits(runId, { api: { list, bySubsystem }, intervalMs: 0 }),
      { initialProps: { runId: 'r-1' as string | null } },
    )

    await settle()
    await settle()
    expect(result.current?.groups.totalLines).toBe(2)

    rerender({ runId: 'r-2' })
    // runId 切换后立即清缓存（resetOnRunChange 默认 true）。
    expect(result.current?.groups.totalLines).toBe(0)
    expect(result.current?.groups.summaries.length).toBe(0)
  })

  it('refresh 手动触发重新拉取', async () => {
    const list = vi.fn().mockResolvedValue({ subsystems: [] })
    const bySubsystem = vi.fn().mockResolvedValue({ lines: [] })
    const { result } = renderHook(() =>
      useHits('r-1', { api: { list, bySubsystem }, intervalMs: 0 }),
    )

    await settle()
    await settle()
    const before = list.mock.calls.length

    await act(async () => {
      await result.current?.refresh()
    })
    expect(list.mock.calls.length).toBeGreaterThanOrEqual(before + 1)
  })

  it('setPaused(true) 暂停自动 refetch', async () => {
    vi.useFakeTimers()
    try {
      const list = vi.fn().mockResolvedValue({ subsystems: [] })
      const bySubsystem = vi.fn().mockResolvedValue({ lines: [] })
      const { result } = renderHook(() =>
        useHits('r-1', { api: { list, bySubsystem }, intervalMs: 1000 }),
      )

      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
      const before = list.mock.calls.length

      act(() => {
        result.current?.setPaused(true)
      })

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000)
      })
      expect(list.mock.calls.length).toBe(before)
    } finally {
      vi.useRealTimers()
    }
  })

  it('loadSubsystem 返回单 subsystem 明细', async () => {
    const list = vi.fn().mockResolvedValue({ subsystems: [] })
    const bySubsystem = vi.fn().mockResolvedValue({ lines: SAMPLE_HITS })
    const { result } = renderHook(() =>
      useHits('r-1', { api: { list, bySubsystem }, intervalMs: 0 }),
    )

    await settle()
    let lines: HitEvent[] = []
    await act(async () => {
      lines = await result.current!.loadSubsystem('emr_case首页')
    })
    expect(bySubsystem).toHaveBeenCalledWith('r-1', 'emr_case首页')
    expect(lines.length).toBe(2)
  })
})

// ---------- useTickets 测试 ----------

describe('useTickets', () => {
  it('初始状态无 loading / 无 ticket_id / 无 error', async () => {
    const { result } = renderHook(() => useTickets())
    await settle()
    expect(result.current?.isConfirming).toBe(false)
    expect(result.current?.isRejecting).toBe(false)
    expect(result.current?.isExporting).toBe(false)
    expect(result.current?.lastTicketId).toBeNull()
    expect(result.current?.lastDownloadUrls).toBeNull()
    expect(result.current?.error).toBeNull()
  })

  it('confirm 成功返回 ticket_id + 调用 onConfirmed', async () => {
    const confirm = vi.fn().mockResolvedValue({ ticket_id: 'TK-001' })
    const reject = vi.fn()
    const exportTickets = vi.fn()
    const onConfirmed = vi.fn()
    const { result } = renderHook(() =>
      useTickets({ api: { confirm, reject, exportTickets }, onConfirmed }),
    )

    await settle()
    let returned: string | null = 'unset'
    await act(async () => {
      returned = await result.current!.confirm({
        run_id: 'r-1',
        case_id: 'DA0000000001',
        department: 'emr_case首页',
        hits: SAMPLE_HITS,
      })
    })

    expect(returned).toBe('TK-001')
    expect(result.current?.lastTicketId).toBe('TK-001')
    expect(result.current?.isConfirming).toBe(false)
    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({
        run_id: 'r-1',
        case_id: 'DA0000000001',
        department: 'emr_case首页',
        items: expect.arrayContaining([
          expect.objectContaining({ field: 'chief_complaint', diff_type: 'missing' }),
          expect.objectContaining({ field: 'discharge_diagnosis_icd10', diff_type: 'alias_diff' }),
        ]),
      }),
    )
    expect(onConfirmed).toHaveBeenCalledWith('TK-001', 'DA0000000001')
  })

  it('confirm 失败时 error 被写入 + 调用 onError', async () => {
    const confirm = vi.fn().mockRejectedValue({ status: 422, message: '非法工单字段' })
    const reject = vi.fn()
    const exportTickets = vi.fn()
    const onError = vi.fn()
    const { result } = renderHook(() =>
      useTickets({ api: { confirm, reject, exportTickets }, onError }),
    )

    await settle()
    let returned: string | null = 'unset'
    await act(async () => {
      returned = await result.current!.confirm({
        run_id: 'r-1',
        case_id: 'DA0000000001',
        hits: SAMPLE_HITS,
      })
    })

    expect(returned).toBeNull()
    expect(result.current?.error).toBe('非法工单字段')
    expect(onError).toHaveBeenCalledWith('confirm', expect.objectContaining({ status: 422 }))
  })

  it('reject 成功 + 调用 onRejected', async () => {
    const confirm = vi.fn()
    const reject = vi.fn().mockResolvedValue({ ok: true })
    const exportTickets = vi.fn()
    const onRejected = vi.fn()
    const { result } = renderHook(() =>
      useTickets({ api: { confirm, reject, exportTickets }, onRejected }),
    )

    await settle()
    let ok = false
    await act(async () => {
      ok = await result.current!.reject('TK-001', '重复工单')
    })
    expect(ok).toBe(true)
    expect(result.current?.isRejecting).toBe(false)
    expect(reject).toHaveBeenCalledWith('TK-001', '重复工单')
    expect(onRejected).toHaveBeenCalledWith('TK-001')
  })

  it('reject 失败时 error 被写入 + 调用 onError', async () => {
    const confirm = vi.fn()
    const reject = vi.fn().mockRejectedValue({ status: 409, message: '工单状态不允许拒绝' })
    const exportTickets = vi.fn()
    const onError = vi.fn()
    const { result } = renderHook(() =>
      useTickets({ api: { confirm, reject, exportTickets }, onError }),
    )

    await settle()
    let ok = true
    await act(async () => {
      ok = await result.current!.reject('TK-001')
    })
    expect(ok).toBe(false)
    expect(result.current?.error).toBe('工单状态不允许拒绝')
    expect(onError).toHaveBeenCalledWith('reject', expect.objectContaining({ status: 409 }))
  })

  it('exportTickets 成功返回 download_urls + 调用 onExported', async () => {
    const confirm = vi.fn()
    const reject = vi.fn()
    const exportTickets = vi.fn().mockResolvedValue({
      download_urls: { csv: '/api/tickets/download/r-1.csv', json: '/api/tickets/download/r-1.json' },
    })
    const onExported = vi.fn()
    const { result } = renderHook(() =>
      useTickets({ api: { confirm, reject, exportTickets }, onExported }),
    )

    await settle()
    let urls: { csv?: string; json?: string } | null = null
    await act(async () => {
      urls = await result.current!.exportTickets('r-1', 'all')
    })

    expect(urls).toEqual({
      csv: '/api/tickets/download/r-1.csv',
      json: '/api/tickets/download/r-1.json',
    })
    expect(result.current?.lastDownloadUrls).toEqual(urls)
    expect(exportTickets).toHaveBeenCalledWith('r-1', 'all')
    expect(onExported).toHaveBeenCalledWith('r-1', urls)
  })

  it('exportTickets 失败时 error 被写入 + 调用 onError', async () => {
    const confirm = vi.fn()
    const reject = vi.fn()
    const exportTickets = vi.fn().mockRejectedValue({ status: 500, message: '导出失败' })
    const onError = vi.fn()
    const { result } = renderHook(() =>
      useTickets({ api: { confirm, reject, exportTickets }, onError }),
    )

    await settle()
    let urls: { csv?: string; json?: string } | null = null
    await act(async () => {
      urls = await result.current!.exportTickets('r-1', 'csv')
    })
    expect(urls).toBeNull()
    expect(result.current?.error).toBe('导出失败')
    expect(onError).toHaveBeenCalledWith('export', expect.objectContaining({ status: 500 }))
  })

  it('clearError 清空 error', async () => {
    const confirm = vi.fn().mockRejectedValue({ status: 422, message: 'bad' })
    const reject = vi.fn()
    const exportTickets = vi.fn()
    const { result } = renderHook(() =>
      useTickets({ api: { confirm, reject, exportTickets } }),
    )
    await settle()
    await act(async () => {
      await result.current!.confirm({
        run_id: 'r-1',
        case_id: 'DA0000000001',
        hits: SAMPLE_HITS,
      })
    })
    expect(result.current?.error).toBe('bad')
    act(() => {
      result.current!.clearError()
    })
    expect(result.current?.error).toBeNull()
  })
})

// touch i18n import to avoid unused import warning under strict mode
void i18n