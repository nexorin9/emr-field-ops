// vitest：覆盖 FileCard 渲染 + 转工单按钮 + 错误处理 + 展开折叠。

import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { FileCard } from './FileCard'
import { ticketsApi } from '@/lib/api'
import type { HitEvent } from '@/lib/api'
import '@/i18n'
import i18n from '@/i18n'

if (i18n.language !== 'zh-CN') {
  i18n.changeLanguage('zh-CN')
}

vi.mock('@/lib/api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api')>('@/lib/api')
  return {
    ...actual,
    ticketsApi: {
      ...actual.ticketsApi,
      confirm: vi.fn(),
    },
  }
})

const mockHits: HitEvent[] = [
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
]

const renderCard = (props: Partial<{ hits: HitEvent[]; subsystem: string; maxRows: number }> = {}) =>
  render(
    <MemoryRouter>
      <FileCard
        subsystem={props.subsystem ?? 'emr_case首页'}
        hits={props.hits ?? mockHits}
        maxRows={props.maxRows}
      />
    </MemoryRouter>,
  )

beforeEach(() => {
  vi.mocked(ticketsApi.confirm).mockReset()
})

describe('FileCard', () => {
  it('渲染 subsystem badge + count + 表格行 + 转工单按钮', () => {
    renderCard()
    expect(screen.getByTestId('file-card-subsystem')).toHaveTextContent('emr_case首页')
    expect(screen.getByTestId('file-card-count')).toHaveTextContent('2')
    const rows = screen.getAllByTestId('file-card-row')
    expect(rows.length).toBe(2)
    expect(screen.getByTestId('file-card-transfer-btn')).toBeInTheDocument()
  })

  it('展示当前病案号', () => {
    renderCard()
    expect(screen.getByTestId('file-card-case-id')).toHaveTextContent('DA1234567890')
  })

  it('diff_type 标签映射到中文', () => {
    renderCard()
    expect(screen.getByText('缺项')).toBeInTheDocument()
    expect(screen.getByText('口径差')).toBeInTheDocument()
  })

  it('severity 标签映射到中文 + 4 色', () => {
    renderCard()
    expect(screen.getByText('错误')).toBeInTheDocument()
    expect(screen.getByText('警告')).toBeInTheDocument()
  })

  it('点击转工单按钮调用 ticketsApi.confirm 并显示 ticket_id', async () => {
    vi.mocked(ticketsApi.confirm).mockResolvedValue({ ticket_id: 'TK-2026-08-27-001' })
    renderCard()
    fireEvent.click(screen.getByTestId('file-card-transfer-btn'))
    await waitFor(() => {
      expect(ticketsApi.confirm).toHaveBeenCalledTimes(1)
    })
    expect(ticketsApi.confirm).toHaveBeenCalledWith({
      run_id: 'r-2026-08-27-test',
      case_id: 'DA1234567890',
      items: [
        expect.objectContaining({ field: 'chief_complaint', diff_type: 'missing', rule_id: '首页-缺项-主诉' }),
        expect.objectContaining({
          field: 'discharge_diagnosis_icd10',
          diff_type: 'alias_diff',
          rule_id: '首页-口径差-出院主诊断ICD10',
        }),
      ],
      department: 'emr_case首页',
    })
    await waitFor(() => {
      expect(screen.getByTestId('file-card-ticket-created')).toHaveTextContent('TK-2026-08-27-001')
    })
  })

  it('转工单失败时显示错误条', async () => {
    vi.mocked(ticketsApi.confirm).mockRejectedValue({ message: '工单冲突' })
    renderCard()
    fireEvent.click(screen.getByTestId('file-card-transfer-btn'))
    await waitFor(() => {
      expect(screen.getByTestId('file-card-error')).toHaveTextContent('工单冲突')
    })
  })

  it('空 hits 显示「该子系统暂无命中」', () => {
    renderCard({ hits: [] })
    expect(screen.getByTestId('file-card-empty')).toBeInTheDocument()
  })

  it('超出 maxRows 后显示「展开更多」按钮，点击展开', async () => {
    const manyHits = Array.from({ length: 60 }).map((_, i) => ({
      ...mockHits[0],
      field: `field_${i}`,
      rule_id: `rule_${i}`,
    }))
    renderCard({ hits: manyHits, maxRows: 50 })
    expect(screen.getAllByTestId('file-card-row').length).toBe(50)
    expect(screen.getByTestId('file-card-expand')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('file-card-expand'))
    await waitFor(() => {
      expect(screen.getAllByTestId('file-card-row').length).toBe(60)
    })
  })

  it('展开后可收起', async () => {
    const manyHits = Array.from({ length: 60 }).map((_, i) => ({
      ...mockHits[0],
      field: `field_${i}`,
      rule_id: `rule_${i}`,
    }))
    renderCard({ hits: manyHits, maxRows: 50 })
    fireEvent.click(screen.getByTestId('file-card-expand'))
    await waitFor(() => {
      expect(screen.getByTestId('file-card-collapse')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTestId('file-card-collapse'))
    await waitFor(() => {
      expect(screen.getAllByTestId('file-card-row').length).toBe(50)
    })
  })

  it('hits.length ≤ maxRows 时不显示展开按钮', () => {
    renderCard({ hits: mockHits, maxRows: 50 })
    expect(screen.queryByTestId('file-card-expand')).not.toBeInTheDocument()
    expect(screen.queryByTestId('file-card-collapse')).not.toBeInTheDocument()
  })
})
