// 主题切换：三态（浅色 / 深色 / 跟随系统）。
//
// - 写入 localStorage(emr.theme)；
// - 在 'auto' 模式下监听 prefers-color-scheme 媒体查询；
// - 通过 data-theme 属性切换 html 根节点；CSS Modules 在对应主题下应用不同变量。
//
// 不引入 zustand / lucide-react / shadcn-ui（项目未依赖），用原生 <select> + CSS Modules。

import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import styles from './Layout.module.css'

export type Theme = 'light' | 'dark' | 'auto'

export const THEME_STORAGE_KEY = 'emr.theme'

export function readStoredTheme(): Theme {
  if (typeof window === 'undefined') return 'light'
  try {
    if (typeof localStorage === 'undefined' || !localStorage) return 'light'
    const raw = localStorage.getItem(THEME_STORAGE_KEY)
    if (raw === 'light' || raw === 'dark' || raw === 'auto') return raw
  } catch {
    // ignore (jsdom opaque origin)
  }
  return 'light'
}

export function applyTheme(theme: Theme): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  if (theme === 'auto') {
    const prefersDark =
      typeof window !== 'undefined' && typeof window.matchMedia === 'function'
        ? window.matchMedia('(prefers-color-scheme: dark)').matches
        : false
    root.setAttribute('data-theme', prefersDark ? 'dark' : 'light')
  } else {
    root.setAttribute('data-theme', theme)
  }
}

export function ThemeToggle() {
  const { t } = useTranslation(['layout'])
  const [theme, setTheme] = useState<Theme>(() => readStoredTheme())

  useEffect(() => {
    applyTheme(theme)
    try {
      if (typeof localStorage !== 'undefined' && localStorage) {
        localStorage.setItem(THEME_STORAGE_KEY, theme)
      }
    } catch {
      // ignore
    }
  }, [theme])

  useEffect(() => {
    if (theme !== 'auto') return
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => applyTheme('auto')
    if (typeof mq.addEventListener === 'function') {
      mq.addEventListener('change', onChange)
      return () => mq.removeEventListener('change', onChange)
    }
    // 旧 API fallback
    if (typeof mq.addListener === 'function') {
      mq.addListener(onChange)
      return () => mq.removeListener(onChange)
    }
    return undefined
  }, [theme])

  const handleChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const next = e.target.value as Theme
    setTheme(next)
  }

  return (
    <label className={styles.themeToggle} data-testid="theme-toggle">
      <span className={styles.themeIcon} aria-hidden="true">
        {theme === 'light' ? '☀' : theme === 'dark' ? '�' : '◐'}
      </span>
      <select
        className={styles.themeSelect}
        value={theme}
        onChange={handleChange}
        aria-label={t('layout:theme_light')}
        data-testid="theme-toggle-select"
      >
        <option value="light">{t('layout:theme_light')}</option>
        <option value="dark">{t('layout:theme_dark')}</option>
        <option value="auto">{t('layout:theme_auto')}</option>
      </select>
    </label>
  )
}

export default ThemeToggle
