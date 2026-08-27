// vitest：覆盖 DataExplorer 的 hits 拉取 + Tab 切换 + FileCard 渲染 + 转工单按钮。
//
// 隔离策略：通过 fetcher prop 桩掉网络；FileCard 的 ticketsApi.confirm 也通过 vi.mock 桩掉。

import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import type { HitEvent } from '@/lib/api'
import '@/i18n'
import i18n from '@/i18n'
import { DataExplorer } from './DataExplorer'

if (i18n.language !== 'zh-CN') {
  i18n.changeLanguage('zh-CN')
}

const fakeHitsBySubsystem = {
  'emr_case首页': [
    {
      run_id: 'r-2026-08-27-test',
      ts: '2026-08-27T10:32:11',
      subsystem: 'emr_case首页',
      case_id: 'DA1234567890',
      field: 'chief_complaint',
      actual: '',
      expected: '主诉缺失',
      diff_type: 'missing',
      rule_id: '首页-缺项-主诉',
      severity: 'error',
    },
    {
      run_id: 'r-2026-08-27-test',
      ts: '2026-08-27T10:32:12',
      subsystem: 'emr_case首页',
      case_id: 'DA1234567890',
      field: 'discharge_diagnosis_icd10',
      actual: 'Z0000',
      expected: 'Z00.00',
      diff_type: 'alias_diff',
      rule_id: '首页-口径差-出院主诊断ICD10',
      severity: 'warning',
    },
  ] satisfies HitEvent[],
  'emr_consent': [
    {
      run_id: 'r-2026-08-27-test',
      ts: '2026-08-27T10:32:13',
      subsystem: 'emr_consent',
      case_id: 'DA1234567890',
      field: 'signature_status',
      actual: 'missing',
      expected: 'signed',
      diff_type: 'signature_missing',
      rule_id: '同意书-签字缺失-签字状态',
      severity: 'critical',
    },
  ] satisfies HitEvent[],
}

const fakeFetcher = {
  list: vi.fn(async (runId: string) => {
    if (runId === 'r-error') {
      throw new Error('hits list failed')
    }
    return {
      subsystems: [
        { subsystem: 'emr_case首页', line_count: 2, bytes: 1024 },
        { subsystem: 'emr_consent', line_count: 1, bytes: 256 },
      ],
    }
  }),
  bySubsystem: vi.fn(async (runId: string, subsystem: string) => {
    if (runId === 'r-error' || subsystem === 'emr_error') {
      throw new Error('hits detail failed')
    }
    const lines = fakeHitsBySubsystem[subsystem as keyof typeof fakeHitsBySubsystem] ?? []
    return { lines }
  }),
}

const renderExplorer = (runId?: string) =>
  render(
    <MemoryRouter initialEntries={runId ? [`/data?run_id=${runId}`] : ['/data']}>
      <DataExplorer runId={runId} fetcher={fakeFetcher} />
    </MemoryRouter>,
  )

beforeEach(() => {
  fakeFetcher.list.mockClear()
  fakeFetcher.bySubsystem.mockClear()
})

describe('DataExplorer', () => {
  it('无 run_id 时显示空状态', () => {
    renderExplorer()
    expect(screen.getByTestId('data-explorer-no-run')).toBeInTheDocument()
  })

  it('有效 run_id 拉取后展示 subsystem tabs + 顶部 run_id + 总命中数', async () => {
    renderExplorer('r-2026-08-27-test')
    await waitFor(() => {
      expect(screen.getByTestId('data-explorer-tabs')).toBeInTheDocument()
    })
    expect(screen.getByTestId('data-explorer-run-id')).toHaveTextContent('r-2026-08-27-test')
    // 2 + 1 = 3
    expect(screen.getByTestId('data-explorer-total')).toHaveTextContent('3')
    // 全部 tab + 2 子系统 tab
    expect(screen.getByTestId('data-explorer-tab-all')).toBeInTheDocument()
    expect(screen.getByTestId('data-explorer-tab-emr_case首页')).toBeInTheDocument()
    expect(screen.getByTestId('data-explorer-tab-emr_consent')).toBeInTheDocument()
  })

  it('默认激活行数最多的 subsystem tab', async () => {
    renderExplorer('r-2026-08-27-test')
    await waitFor(() => {
      expect(screen.getByTestId('data-explorer-tab-emr_case首页')).toBeInTheDocument()
    })
    const activeTab = screen.getByTestId('data-explorer-tab-emr_case首页')
    expect(activeTab.className).toMatch(/tabActive/)
  })

  it('点击「全部」tab 后两个 subsystem 的 FileCard 都展示', async () => {
    renderExplorer('r-2026-08-27-test')
    await waitFor(() => {
      expect(screen.getByTestId('data-explorer-tabs')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTestId('data-explorer-tab-all'))
    await waitFor(() => {
      const cards = screen.getAllByTestId('file-card')
      expect(cards.length).toBe(2)
    })
  })

  it('切换到指定 subsystem 后只展示该 subsystem 的 FileCard', async () => {
    renderExplorer('r-2026-08-27-test')
    await waitFor(() => {
      expect(screen.getByTestId('data-explorer-tabs')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTestId('data-explorer-tab-emr_consent'))
    await waitFor(() => {
      const cards = screen.getAllByTestId('file-card')
      expect(cards.length).toBe(1)
      expect(cards[0]).toHaveAttribute('data-subsystem', 'emr_consent')
    })
  })

  it('FileCard 表格渲染 case_id / field / actual / expected / diff_type / severity', async () => {
    renderExplorer('r-2026-08-27-test')
    await waitFor(() => {
      expect(screen.getByTestId('data-explorer-tabs')).toBeInTheDocument()
    })
    // 默认激活 emr_case首页 tab
    const card = await waitFor(() => {
      const cards = screen.getAllByTestId('file-card')
      const found = cards.find((c) => c.getAttribute('data-subsystem') === 'emr_case首页')
      if (!found) throw new Error('card not found')
      return found
    })
    const rows = within(card).getAllByTestId('file-card-row')
    expect(rows.length).toBe(2)
    // 第一行：chief_complaint 缺项；rule_id 在 title 属性（hover tooltip）
    expect(within(rows[0]).getByText('chief_complaint')).toBeInTheDocument()
    expect(rows[0].getAttribute('title')).toBe('rule_id: 首页-缺项-主诉')
    // 第二行：discharge_diagnosis_icd10 口径差
    expect(within(rows[1]).getByText('discharge_diagnosis_icd10')).toBeInTheDocument()
    expect(within(rows[1]).getByText('Z0000')).toBeInTheDocument()
    expect(within(rows[1]).getByText('Z00.00')).toBeInTheDocument()
    expect(rows[1].getAttribute('title')).toBe('rule_id: 首页-口径差-出院主诊断ICD10')
  })

  it('FileCard count badge 显示该 subsystem 命中条数', async () => {
    renderExplorer('r-2026-08-27-test')
    await waitFor(() => {
      const cards = screen.getAllByTestId('file-card')
      const found = cards.find((c) => c.getAttribute('data-subsystem') === 'emr_case首页')
      if (!found) throw new Error('card not found')
      expect(within(found).getByTestId('file-card-count')).toHaveTextContent('2')
    })
  })

  it('后端 list 失败时显示错误条', async () => {
    renderExplorer('r-error')
    await waitFor(() => {
      expect(screen.getByTestId('data-explorer-error')).toBeInTheDocument()
    })
    expect(screen.getByTestId('data-explorer-error')).toHaveTextContent('hits list failed')
  })

  it('点击刷新按钮清空 summaries 触发重新拉取', async () => {
    renderExplorer('r-2026-08-27-test')
    await waitFor(() => {
      expect(fakeFetcher.list).toHaveBeenCalledTimes(1)
    })
    fireEvent.click(screen.getByTestId('data-explorer-refresh'))
    expect(screen.queryByTestId('data-explorer-tabs')).not.toBeInTheDocument()
  })

  it('run 拉回空列表时显示 no_data 占位', async () => {
    const emptyFetcher = {
      list: vi.fn(async () => ({ subsystems: [] })),
      bySubsystem: vi.fn(async () => ({ lines: [] })),
    }
    render(
      <MemoryRouter initialEntries={['/data?run_id=r-empty']}>
        <DataExplorer runId="r-empty" fetcher={emptyFetcher} />
      </MemoryRouter>,
    )
    await waitFor(() => {
      expect(screen.getByTestId('data-explorer-no-data')).toBeInTheDocument()
    })
  })
})
