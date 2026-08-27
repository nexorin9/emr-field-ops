// 语言切换：zh-CN / en-US。
//
// - 写入 localStorage(emr.lang)；
// - 调 i18n.changeLanguage 让 react-i18next 同步刷新所有 useTranslation 组件；
// - 在挂载时同步 localStorage 持久值到 i18next（覆盖初始化默认值），便于刷新后保留语言。

import { useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import styles from './Layout.module.css'

export const LANG_STORAGE_KEY = 'emr.lang'

export const SUPPORTED_LANGS = ['zh-CN', 'en-US'] as const
export type SupportedLang = (typeof SUPPORTED_LANGS)[number]

export function readStoredLang(): SupportedLang {
  if (typeof window === 'undefined') return 'zh-CN'
  try {
    if (typeof localStorage === 'undefined' || !localStorage) return 'zh-CN'
    const raw = localStorage.getItem(LANG_STORAGE_KEY)
    if (raw === 'zh-CN' || raw === 'en-US') return raw
  } catch {
    // ignore
  }
  return 'zh-CN'
}

export function LanguageSwitch() {
  const { i18n, t } = useTranslation(['layout'])

  // 挂载时同步 localStorage 持久值
  useEffect(() => {
    const stored = readStoredLang()
    if (stored !== i18n.language) {
      void i18n.changeLanguage(stored)
    }
    // 仅在挂载时执行一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const next = e.target.value as SupportedLang
    if (next === i18n.language) return
    void i18n.changeLanguage(next)
    try {
      if (typeof localStorage !== 'undefined' && localStorage) {
        localStorage.setItem(LANG_STORAGE_KEY, next)
      }
    } catch {
      // ignore
    }
  }

  return (
    <label className={styles.langSwitch} data-testid="language-switch">
      <span className={styles.langIcon} aria-hidden="true">
        🌐
      </span>
      <select
        className={styles.langSelect}
        value={i18n.language}
        onChange={handleChange}
        aria-label={t('layout:lang_zh')}
        data-testid="language-switch-select"
      >
        <option value="zh-CN">{t('layout:lang_zh')}</option>
        <option value="en-US">{t('layout:lang_en')}</option>
      </select>
    </label>
  )
}

export default LanguageSwitch
