// vitest：覆盖 ThemeToggle 三态切换 + localStorage 持久化 + 根节点 data-theme 属性。
//
// jsdom 默认 opaque origin，localStorage 访问抛 SecurityError；用 vi.stubGlobal 注入内存存储
// 保证组件的 localStorage 调用落到可控的 store。

import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import '@/i18n'
import i18n from '@/i18n'
import { ThemeToggle, THEME_STORAGE_KEY, applyTheme } from './ThemeToggle'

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
  document.documentElement.removeAttribute('data-theme')
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ThemeToggle', () => {
  it('默认渲染浅色 + 写入 localStorage + 应用 data-theme=light', () => {
    render(<ThemeToggle />)
    const select = screen.getByTestId('theme-toggle-select') as HTMLSelectElement
    expect(select.value).toBe('light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(store[THEME_STORAGE_KEY]).toBe('light')
  })

  it('切换到 dark 后根节点 data-theme=dark + localStorage 更新', () => {
    render(<ThemeToggle />)
    const select = screen.getByTestId('theme-toggle-select')
    fireEvent.change(select, { target: { value: 'dark' } })
    expect((select as HTMLSelectElement).value).toBe('dark')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(store[THEME_STORAGE_KEY]).toBe('dark')
  })

  it('切换到 auto 时根据 matchMedia 推断 data-theme', () => {
    render(<ThemeToggle />)
    const select = screen.getByTestId('theme-toggle-select')
    fireEvent.change(select, { target: { value: 'auto' } })
    expect((select as HTMLSelectElement).value).toBe('auto')
    expect(store[THEME_STORAGE_KEY]).toBe('auto')
    const attr = document.documentElement.getAttribute('data-theme')
    expect(['light', 'dark']).toContain(attr)
  })

  it('挂载时读 localStorage 持久值（dark）', () => {
    store[THEME_STORAGE_KEY] = 'dark'
    render(<ThemeToggle />)
    const select = screen.getByTestId('theme-toggle-select') as HTMLSelectElement
    expect(select.value).toBe('dark')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
  })

  it('localStorage 含非法值时回退到 light', () => {
    store[THEME_STORAGE_KEY] = 'rainbow'
    render(<ThemeToggle />)
    const select = screen.getByTestId('theme-toggle-select') as HTMLSelectElement
    expect(select.value).toBe('light')
  })

  it('applyTheme 显式设置 data-theme 属性', () => {
    applyTheme('dark')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    applyTheme('light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
  })

  it('localStorage 抛错时不阻塞渲染（SecurityError 兜底）', () => {
    vi.unstubAllGlobals()
    vi.stubGlobal('localStorage', {
      length: 0,
      clear() {},
      getItem() {
        return null
      },
      key() {
        return null
      },
      removeItem() {},
      setItem() {
        throw new Error('SecurityError: opaque origin')
      },
    })
    render(<ThemeToggle />)
    const select = screen.getByTestId('theme-toggle-select')
    fireEvent.change(select, { target: { value: 'dark' } })
    expect((select as HTMLSelectElement).value).toBe('dark')
  })
})
