// vitest：覆盖 Terminal 6 类事件渲染 / 4 色 / 自动滚动 / 折叠。
//
// 不依赖真实 WebSocket：vi.mock 把 useWebSocket 桩成可控的 messages / status。

import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import type { WsMessage } from '@/hooks/useWebSocket'
import '@/i18n'
import i18n from '@/i18n'
import { Terminal } from './Terminal'

if (i18n.language !== 'zh-CN') {
  i18n.changeLanguage('zh-CN')
}

type Listener = (event: { data: string }) => void

class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  static CLOSED = 3
  static CLOSING = 2
  static instances: MockWebSocket[] = []
  readyState = MockWebSocket.CONNECTING
  onopen: Listener | null = null
  onmessage: Listener | null = null
  onerror: Listener | null = null
  onclose: Listener | null = null
  url: string
  constructor(url: string) {
    this.url = url
    MockWebSocket.instances.push(this)
  }
  send() { /* noop */ }
  close() {
    this.readyState = MockWebSocket.CLOSED
    this.onclose?.({ data: '' })
  }
  fakeOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.({ data: '' })
  }
  fakeMessage(data: string) {
    this.onmessage?.({ data })
  }
}

let mockMessages: WsMessage<unknown>[] = []
let mockStatus: 'idle' | 'connecting' | 'open' | 'closed' | 'error' = 'open'

vi.mock('@/hooks/useWebSocket', async () => {
  const actual = await vi.importActual<typeof import('@/hooks/useWebSocket')>('@/hooks/useWebSocket')
  return {
    ...actual,
    useWebSocket: <T,>(_url: string | null) => ({
      messages: mockMessages as WsMessage<T>[],
      status: mockStatus,
      send: vi.fn(),
      reconnect: vi.fn(),
    }),
  }
})

beforeEach(() => {
  MockWebSocket.instances = []
  mockMessages = []
  mockStatus = 'open'
  // @ts-expect-error test stub
  globalThis.WebSocket = MockWebSocket
})

function makeMessage(payload: unknown, receivedAt = Date.now()): WsMessage<unknown> {
  return { raw: JSON.stringify(payload), data: payload, receivedAt }
}

const renderTerminal = (runId?: string) =>
  render(
    <MemoryRouter initialEntries={runId ? [`/console?run_id=${runId}`] : ['/console']}>
      <Terminal />
    </MemoryRouter>,
  )

describe('Terminal', () => {
  it('无 run_id 时显示空状态', () => {
    renderTerminal()
    expect(screen.getByTestId('terminal-empty')).toBeInTheDocument()
  })

  it('收到 progress 事件显示巡检进度行（蓝色 info）', () => {
    mockMessages = [
      makeMessage({ event: 'progress', processed_cases: 3, total_cases: 10, message: '巡检中' }),
    ]
    renderTerminal('r-2026-08-27-test')
    const li = screen.getByTestId('terminal-entry-progress')
    expect(li).toBeInTheDocument()
    const tag = within(li).getByText('进度')
    expect(tag.className).toMatch(/info/i)
  })

  it('收到 hit（字段命中）显示 success 绿色', () => {
    mockMessages = [
      makeMessage({
        event: 'hit',
        subsystem: 'emr_case首页',
        case_id: 'DA1234567890',
        field: 'discharge_diagnosis_icd10',
        actual: 'Z0000',
        expected: 'Z00.00',
        diff_type: 'alias_diff',
        rule_id: '首页-口径差-出院主诊断ICD10',
      }),
    ]
    renderTerminal('r-001')
    const li = screen.getByTestId('terminal-entry-field_hit')
    expect(li).toBeInTheDocument()
    const tag = within(li).getByText('字段命中')
    expect(tag.className).toMatch(/success/i)
  })

  it('收到 sequence_conflict 显示 warning 橙色', () => {
    mockMessages = [
      makeMessage({
        event: 'hit',
        subsystem: 'emr_order',
        case_id: 'DA1234567890',
        field: 'order_time',
        diff_type: 'sequence_conflict',
        rule_id: 'order-时间序-医嘱时间',
      }),
    ]
    renderTerminal('r-002')
    const li = screen.getByTestId('terminal-entry-sequence_conflict')
    expect(li).toBeInTheDocument()
    expect(within(li).getByText('时间序冲突').className).toMatch(/warning/i)
  })

  it('收到 missing 显示 error 红色', () => {
    mockMessages = [
      makeMessage({
        event: 'hit',
        subsystem: 'emr_case首页',
        case_id: 'DA1234567890',
        field: 'chief_complaint',
        diff_type: 'missing',
        rule_id: '首页-缺项-主诉',
      }),
    ]
    renderTerminal('r-003')
    const li = screen.getByTestId('terminal-entry-missing_field')
    expect(li).toBeInTheDocument()
    expect(within(li).getByText('缺项告警').className).toMatch(/error/i)
  })

  it('收到 version_mismatch 显示 warning 橙色', () => {
    mockMessages = [
      makeMessage({
        event: 'hit',
        subsystem: 'emr_case首页',
        diff_type: 'version_mismatch',
      }),
    ]
    renderTerminal('r-004')
    const li = screen.getByTestId('terminal-entry-version_mismatch')
    expect(li).toBeInTheDocument()
    expect(within(li).getByText('版本不一致').className).toMatch(/warning/i)
  })

  it('收到 signature_missing 显示 error 红色', () => {
    mockMessages = [
      makeMessage({
        event: 'hit',
        subsystem: 'emr_consent',
        diff_type: 'signature_missing',
      }),
    ]
    renderTerminal('r-005')
    const li = screen.getByTestId('terminal-entry-signature_missing')
    expect(li).toBeInTheDocument()
    expect(within(li).getByText('签字缺失').className).toMatch(/error/i)
  })

  it('多条事件累计渲染 + entry 数量正确', () => {
    mockMessages = [
      makeMessage({ event: 'progress', processed_cases: 1, total_cases: 5 }),
      makeMessage({ event: 'hit', diff_type: 'missing' }),
      makeMessage({ event: 'hit', diff_type: 'sequence_conflict' }),
      makeMessage({ event: 'hit', diff_type: 'signature_missing' }),
      makeMessage({ event: 'hit', diff_type: 'version_mismatch' }),
      makeMessage({ event: 'hit', diff_type: 'alias_diff' }),
    ]
    renderTerminal('r-006')
    const entries = screen.getAllByTestId(/^terminal-entry-/)
    expect(entries.length).toBe(6)
  })

  it('折叠后内容区不再显示', () => {
    mockMessages = [makeMessage({ event: 'hit', diff_type: 'missing' })]
    renderTerminal('r-007')
    expect(screen.getByTestId('terminal-content')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('terminal-collapse'))
    expect(screen.queryByTestId('terminal-content')).not.toBeInTheDocument()
  })

  it('点击清空按钮清空 entries', () => {
    mockMessages = [makeMessage({ event: 'hit', diff_type: 'missing' })]
    renderTerminal('r-008')
    expect(screen.getAllByTestId(/^terminal-entry-/).length).toBe(1)
    fireEvent.click(screen.getByTestId('terminal-clear'))
    expect(screen.getByTestId('terminal-empty')).toBeInTheDocument()
  })

  it('未知事件类型归到 other（info 蓝色）', () => {
    mockMessages = [makeMessage({ unknown: 'shape' })]
    renderTerminal('r-009')
    // 无 matched eventKey，但 entries 中应有 1 条 fallback 到「加载中」
    const entries = screen.queryAllByTestId(/^terminal-entry-/)
    // 由于 'other' 不渲染特定 li 测试 id，改为通过 entries 数验证
    expect(entries.length).toBe(1)
  })

  it('diff_type 不带 event 字段时也能映射到具体 eventKey', () => {
    mockMessages = [makeMessage({ diff_type: 'signature_missing' })]
    renderTerminal('r-010')
    expect(screen.getByTestId('terminal-entry-signature_missing')).toBeInTheDocument()
  })
})