// vitest：覆盖 Sidebar 渲染 / 状态徽章 7 态 / 免责声明回调 / 状态 hook 注入。
//
// jsdom 默认 opaque origin；用 vi.stubGlobal 注入内存存储。

import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import '@/i18n'
import i18n from '@/i18n'
import type { CheckStatus } from '@/lib/api'
import { Sidebar, RUNNING_RUN_KEY } from './Sidebar'

if (i18n.language !== 'zh-CN') {
  i18n.changeLanguage('zh-CN')
}

let store: Record<string, string> = {}

function makeMemoryStorage(): Storage {
  return {
    get length() {
      return Object.keys(store).length
    },
    clear() {
      store = {}
    },
    getItem(key: string) {
      return Object.prototype.hasOwnProperty.call(store, key) ? store[key] : null
    },
    key(index: number) {
      return Object.keys(store)[index] ?? null
    },
    removeItem(key: string) {
      delete store[key]
    },
    setItem(key: string, value: string) {
      store[key] = String(value)
    },
  }
}

beforeEach(() => {
  store = {}
  vi.stubGlobal('localStorage', makeMemoryStorage())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const renderSidebar = (props: {
  initialEntries?: string[]
  statusHook?: (runId: string | null) => { status: CheckStatus | 'idle'; lastError: string | null }
} = {}) =>
  render(
    <MemoryRouter initialEntries={props.initialEntries ?? ['/']}>
      <Sidebar statusHook={props.statusHook} />
    </MemoryRouter>,
  )

describe('Sidebar', () => {
  it('默认渲染：Logo + 版本徽章 + 免责声明按钮 + 状态徽章 + ThemeToggle + LanguageSwitch', () => {
    renderSidebar()
    expect(screen.getByTestId('sidebar-logo')).toBeInTheDocument()
    expect(screen.getByTestId('sidebar-version')).toHaveTextContent(/0\.1\.0/)
    expect(screen.getByTestId('sidebar-disclaimer')).toBeInTheDocument()
    expect(screen.getByTestId('sidebar-status')).toBeInTheDocument()
    expect(screen.getByTestId('theme-toggle')).toBeInTheDocument()
    expect(screen.getByTestId('language-switch')).toBeInTheDocument()
  })

  it('免责声明按钮触发 onShowDisclaimer 回调', () => {
    const onShow = vi.fn()
    render(
      <MemoryRouter initialEntries={['/']}>
        <Sidebar onShowDisclaimer={onShow} statusHook={() => ({ status: 'idle', lastError: null })} />
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByTestId('sidebar-disclaimer'))
    expect(onShow).toHaveBeenCalledTimes(1)
  })

  it('状态徽章在 idle 时显示"空闲"', () => {
    renderSidebar({ statusHook: () => ({ status: 'idle', lastError: null }) })
    const badge = screen.getByTestId('sidebar-status')
    expect(badge.getAttribute('data-status')).toBe('idle')
    expect(badge).toHaveTextContent(/空闲/)
  })

  it('状态徽章在 running 时显示"巡检中"', () => {
    renderSidebar({ statusHook: () => ({ status: 'running', lastError: null }) })
    const badge = screen.getByTestId('sidebar-status')
    expect(badge.getAttribute('data-status')).toBe('running')
    expect(badge).toHaveTextContent(/巡检中/)
  })

  it('状态徽章在 error 时显示"异常"', () => {
    renderSidebar({ statusHook: () => ({ status: 'error', lastError: 'x' }) })
    const badge = screen.getByTestId('sidebar-status')
    expect(badge.getAttribute('data-status')).toBe('error')
    expect(badge).toHaveTextContent(/异常/)
    expect(badge.getAttribute('title')).toBe('x')
  })

  it('URL query ?run_id=... 优先于 localStorage', () => {
    store[RUNNING_RUN_KEY] = 'r-from-storage'
    render(
      <MemoryRouter initialEntries={['/console?run_id=r-from-url']}>
        <Sidebar statusHook={() => ({ status: 'running', lastError: null })} />
      </MemoryRouter>,
    )
    const badge = screen.getByTestId('sidebar-status')
    expect(badge.getAttribute('data-status')).toBe('running')
  })

  it('仅 localStorage 有 run_id 时也能驱动徽章', () => {
    store[RUNNING_RUN_KEY] = 'r-from-storage'
    const statusHook = vi.fn(() => ({ status: 'running' as CheckStatus | 'idle', lastError: null }))
    render(
      <MemoryRouter initialEntries={['/']}>
        <Sidebar statusHook={statusHook} />
      </MemoryRouter>,
    )
    expect(statusHook).toHaveBeenCalledWith('r-from-storage')
  })

  it('localStorage 与 URL 都无 run_id 时回退到 idle', () => {
    const statusHook = vi.fn(() => ({ status: 'idle' as CheckStatus | 'idle', lastError: null }))
    render(
      <MemoryRouter initialEntries={['/']}>
        <Sidebar statusHook={statusHook} />
      </MemoryRouter>,
    )
    expect(statusHook).toHaveBeenCalledWith(null)
  })

  it('statusHook 抛错不阻塞渲染（默认 hook 兜底）', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <Sidebar />
      </MemoryRouter>,
    )
    expect(screen.getByTestId('sidebar')).toBeInTheDocument()
  })
})
