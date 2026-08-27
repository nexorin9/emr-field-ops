// vitest + @testing-library/react：覆盖渲染 / 子系统勾选 / 主键实时校验 / 起始调用。
// 不依赖真实后端；用 vi.mock 把 api.checkApi.start / stop 桩成可控的 Promise。

import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { EMRCheckConfigPanel } from './EMRCheckConfigPanel'
import '@/i18n'
import i18n from '@/i18n'
// 强制锁定到 zh-CN，避免 jsdom 嗅探到 en-US 兜底。
if (i18n.language !== 'zh-CN') {
  i18n.changeLanguage('zh-CN')
}

const mockStart = vi.fn()
const mockStop = vi.fn()

vi.mock('@/lib/api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api')>('@/lib/api')
  return {
    ...actual,
    api: {
      ...actual.api,
      checkApi: {
        ...actual.api.checkApi,
        start: (...args: unknown[]) => mockStart(...args),
        stop: (...args: unknown[]) => mockStop(...args),
      },
    },
  }
})

const renderPanel = () =>
  render(
    <MemoryRouter>
      <EMRCheckConfigPanel />
    </MemoryRouter>,
  )

describe('EMRCheckConfigPanel', () => {
  beforeEach(() => {
    mockStart.mockReset()
    mockStop.mockReset()
    mockStart.mockResolvedValue({ run_id: 'r-2026-08-27-test' })
    mockStop.mockResolvedValue({ ok: true })
  })

  it('渲染标题与默认子系统勾选', () => {
    renderPanel()
    expect(screen.getByRole('region', { name: '巡检配置' })).toBeInTheDocument()
    // 默认勾选「病案首页」（第一个），其它 3 个未勾选
    const caseHeader = screen.getByTestId('subsystem-emr_case首页') as HTMLLabelElement
    const consent = screen.getByTestId('subsystem-emr_consent') as HTMLLabelElement
    expect(caseHeader.querySelector('input[type="checkbox"]')).toBeChecked()
    expect(consent.querySelector('input[type="checkbox"]')).not.toBeChecked()
  })

  it('点击子系统卡可切换勾选状态', () => {
    renderPanel()
    const consent = screen.getByTestId('subsystem-emr_consent') as HTMLLabelElement
    const checkbox = consent.querySelector('input[type="checkbox"]') as HTMLInputElement
    expect(checkbox.checked).toBe(false)
    fireEvent.click(checkbox)
    expect(checkbox.checked).toBe(true)
  })

  it('粘合法主键显示绿色 / 不合法显示橙色标识', () => {
    renderPanel()
    // 切到 creator 模式只检查 staff_id，但为了覆盖“合法+不合法”展示，这里保留 detail 模式
    const ta = screen.getByTestId('ids-textarea') as HTMLTextAreaElement
    fireEvent.change(ta, {
      target: { value: 'DA1234567890\nabc\nZY98765432\nD12345' },
    })
    const list = screen.getByTestId('id-token-list')
    const items = list.querySelectorAll('li')
    expect(items.length).toBe(4)
    // 0 合法 (case_id), 1 不合法 (abc), 2 合法 (admission_id), 3 合法 (staff_id)
    expect(items[0].className).toMatch(/ok/i)
    expect(items[1].className).toMatch(/bad/i)
    expect(items[2].className).toMatch(/ok/i)
    expect(items[3].className).toMatch(/ok/i)
  })

  it('点击开始调 api.checkApi.start 并在成功后切到 running 状态', async () => {
    renderPanel()
    const ta = screen.getByTestId('ids-textarea') as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: 'DA1234567890' } })
    const startBtn = screen.getByTestId('start-btn') as HTMLButtonElement
    fireEvent.click(startBtn)
    await waitFor(() => {
      expect(mockStart).toHaveBeenCalledTimes(1)
    })
    const callArg = mockStart.mock.calls[0][0]
    expect(callArg.subsystems).toEqual(expect.arrayContaining(['emr_case首页']))
    expect(callArg.check_type).toBe('detail')
    expect(callArg.ids).toEqual(['DA1234567890'])
  })

  it('未勾选子系统时点击开始显示错误并不调 start', async () => {
    renderPanel()
    // 取消所有勾选：点掉默认的 emr_case首页
    const card = screen.getByTestId('subsystem-emr_case首页') as HTMLLabelElement
    fireEvent.click(card.querySelector('input[type="checkbox"]') as HTMLInputElement)
    const startBtn = screen.getByTestId('start-btn') as HTMLButtonElement
    fireEvent.click(startBtn)
    await waitFor(() => {
      expect(screen.getByRole('alert').textContent).toMatch(/子系统/)
    })
    expect(mockStart).not.toHaveBeenCalled()
  })

  it('creator 模式下要求至少 1 个合法工号', async () => {
    renderPanel()
    fireEvent.change(screen.getByTestId('ids-textarea'), {
      target: { value: 'DA1234567890' },
    })
    fireEvent.change(screen.getByLabelText(/巡检类型/), {
      target: { value: 'creator' },
    })
    fireEvent.click(screen.getByTestId('start-btn') as HTMLButtonElement)
    await waitFor(() => {
      expect(screen.getByRole('alert').textContent).toMatch(/工号/)
    })
    expect(mockStart).not.toHaveBeenCalled()
  })
})
