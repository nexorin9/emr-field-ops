// 顶部 Sidebar：Logo + 状态徽章 + 免责声明按钮 + 主题/语言切换。
//
// - 状态徽章实时显示当前 run 的 CheckStatus（通过 useCheckStatus 轮询 /api/check/status）；
// - runId 优先从 URL ?run_id= 读取，再退到 localStorage(emr.running_run_id)，便于从 /config 跳到其他页后徽章仍可见；
// - 免责声明按钮触发 onShowDisclaimer 回调，由父组件（App.tsx）弹窗或跳转；
// - 状态徽章颜色与 Terminal / FileCard / EnvironmentCheck 配色一致（绿/橙/红/灰）。
//
// 不引入 zustand / lucide-react / shadcn-ui（项目未依赖），全部原生 <button>/<span>/CSS Modules。

import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSearchParams, Link } from 'react-router-dom'
import { useCheckStatus } from '@/hooks/useCheckStatus'
import type { CheckStatus } from '@/lib/api'
import { ThemeToggle } from './ThemeToggle'
import { LanguageSwitch } from './LanguageSwitch'
import styles from './Layout.module.css'

export const RUNNING_RUN_KEY = 'emr.running_run_id'

function readRunningRunId(): string | null {
  if (typeof window === 'undefined') return null
  try {
    if (typeof localStorage === 'undefined' || !localStorage) return null
    return localStorage.getItem(RUNNING_RUN_KEY)
  } catch {
    return null
  }
}

interface SidebarProps {
  /** 主动显示免责声明弹窗/页面的回调。 */
  onShowDisclaimer?: () => void
  /** 自定义状态获取器（便于测试桩掉）。 */
  fetcher?: (runId: string) => Promise<unknown>
  /** 自定义 useCheckStatus 实现（便于测试桩掉）。 */
  statusHook?: (runId: string | null) => { status: CheckStatus | 'idle'; lastError: string | null }
}

export function Sidebar({ onShowDisclaimer, statusHook }: SidebarProps) {
  const { t } = useTranslation(['common', 'layout', 'license', 'nav'])
  const [searchParams] = useSearchParams()
  const urlRunId = searchParams.get('run_id')
  const [storedRunId, setStoredRunId] = useState<string | null>(() => readRunningRunId())
  const effectiveRunId = urlRunId ?? storedRunId ?? ''

  // 监听 localStorage 变化（跨页 tab 同步 + 同 tab 内的 setItem 主动刷新）
  useEffect(() => {
    const refresh = () => setStoredRunId(readRunningRunId())
    window.addEventListener('storage', refresh)
    // 同 tab 内轮询兜底（setItem 不触发 storage 事件）
    const id = window.setInterval(refresh, 1000)
    return () => {
      window.removeEventListener('storage', refresh)
      window.clearInterval(id)
    }
  }, [])

  const internal = useCheckStatus(effectiveRunId || null, { pollWhenEmpty: false })
  const hookResult = statusHook?.(effectiveRunId || null)
  const status = hookResult?.status ?? internal.status
  const lastError = hookResult?.lastError ?? internal.lastError

  return (
    <header className={styles.sidebar} data-testid="sidebar">
      <div className={styles.sidebarLeft}>
        <Link to="/" className={styles.logoLink} data-testid="sidebar-logo">
          <span className={styles.logoIcon} aria-hidden="true">
            ◆
          </span>
          <span className={styles.logoText}>{t('layout:app_short')}</span>
        </Link>
        <span className={styles.versionBadge} data-testid="sidebar-version">
          {t('layout:version')} 0.1.0
        </span>
      </div>

      <div className={styles.sidebarCenter}>
        <button
          type="button"
          className={styles.disclaimer}
          onClick={onShowDisclaimer}
          data-testid="sidebar-disclaimer"
          title={t('license:title')}
        >
          <span className={styles.disclaimerIcon} aria-hidden="true">
            ⚠
          </span>
          <span className={styles.disclaimerText}>{t('layout:disclaimer_short')}</span>
        </button>
      </div>

      <div className={styles.sidebarRight}>
        <span
          className={`${styles.statusBadge} ${statusBadgeClass(status)}`}
          data-testid="sidebar-status"
          data-status={status}
          title={lastError ?? ''}
        >
          <span
            className={`${styles.statusDot} ${status === 'running' ? styles.statusDotRunning : ''}`}
            aria-hidden="true"
          />
          <span>{statusLabel(status, t)}</span>
        </span>
        <ThemeToggle />
        <LanguageSwitch />
      </div>
    </header>
  )
}

function statusBadgeClass(status: CheckStatus | 'idle'): string {
  switch (status) {
    case 'running':
      return styles.statusBadgeRunning ?? ''
    case 'stopping':
      return styles.statusBadgeStopping ?? ''
    case 'done':
      return styles.statusBadgeDone ?? ''
    case 'partial_fail':
      return styles.statusBadgeWarn ?? ''
    case 'cancelled':
      return styles.statusBadgeMuted ?? ''
    case 'error':
      return styles.statusBadgeError ?? ''
    case 'idle':
    default:
      return styles.statusBadgeIdle ?? ''
  }
}

function statusLabel(
  status: CheckStatus | 'idle',
  t: (key: string) => string,
): string {
  switch (status) {
    case 'idle':
      return t('layout:status_idle')
    case 'running':
      return t('layout:status_running')
    case 'stopping':
      return t('layout:status_stopping')
    case 'done':
      return t('layout:status_done')
    case 'partial_fail':
      return t('layout:status_partial_fail')
    case 'cancelled':
      return t('layout:status_cancelled')
    case 'error':
      return t('layout:status_error')
    default:
      return String(status)
  }
}

export default Sidebar
