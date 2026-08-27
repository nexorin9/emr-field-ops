// vitest：覆盖 LanguageSwitch 双语切换 + i18n.changeLanguage + localStorage 持久化。
//
// jsdom 默认 opaque origin；用 vi.stubGlobal 注入内存存储。

import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import '@/i18n'
import i18n from '@/i18n'
import { LanguageSwitch, LANG_STORAGE_KEY } from './LanguageSwitch'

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

beforeEach(async () => {
  store = {}
  vi.stubGlobal('localStorage', makeMemoryStorage())
  await i18n.changeLanguage('zh-CN')
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('LanguageSwitch', () => {
  it('默认选中 zh-CN（i18n.language 初始值）', () => {
    render(<LanguageSwitch />)
    const select = screen.getByTestId('language-switch-select') as HTMLSelectElement
    expect(select.value).toBe('zh-CN')
  })

  it('切换到 en-US 时 i18n.language 同步更新 + localStorage 写入', async () => {
    render(<LanguageSwitch />)
    const select = screen.getByTestId('language-switch-select')
    fireEvent.change(select, { target: { value: 'en-US' } })
    await waitFor(() => {
      expect(i18n.language).toBe('en-US')
    })
    expect(store[LANG_STORAGE_KEY]).toBe('en-US')
  })

  it('localStorage 持久值 en-US 挂载时自动恢复', async () => {
    store[LANG_STORAGE_KEY] = 'en-US'
    await i18n.changeLanguage('zh-CN')
    render(<LanguageSwitch />)
    const select = screen.getByTestId('language-switch-select') as HTMLSelectElement
    await waitFor(() => {
      expect(i18n.language).toBe('en-US')
    })
    expect(select.value).toBe('en-US')
  })

  it('localStorage 含非法值时回退到 zh-CN', () => {
    store[LANG_STORAGE_KEY] = 'fr-FR'
    render(<LanguageSwitch />)
    const select = screen.getByTestId('language-switch-select') as HTMLSelectElement
    expect(select.value).toBe('zh-CN')
  })

  it('localStorage 抛错时不阻塞切换（SecurityError 兜底）', async () => {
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
    render(<LanguageSwitch />)
    const select = screen.getByTestId('language-switch-select')
    fireEvent.change(select, { target: { value: 'en-US' } })
    await waitFor(() => {
      expect(i18n.language).toBe('en-US')
    })
  })

  it('重复选择同一语言不重复触发 changeLanguage', async () => {
    render(<LanguageSwitch />)
    const select = screen.getByTestId('language-switch-select')
    const changeSpy = vi.spyOn(i18n, 'changeLanguage')
    fireEvent.change(select, { target: { value: 'zh-CN' } })
    expect(changeSpy).not.toHaveBeenCalled()
    changeSpy.mockRestore()
  })
})
