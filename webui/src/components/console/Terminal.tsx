// 实时命中终端。
//
// 订阅 /api/check/ws/{run_id}（由 URL query 传入 run_id），把 WS 消息按事件类型映射为
// 6 类业务事件 + 4 色（info / success / warning / error）：
//   - 巡检进度 → info   （蓝色）
//   - 字段命中 → success（绿色）
//   - 时间序冲突 → warning（橙色）
//   - 缺项告警 → error  （红色）
//   - 版本不一致 → warning（橙色）
//   - 签字缺失 → error  （红色）
// 不依赖 zustand / lucide-react（项目未引入），全部 useState + useRef + 原生 CSS。
// 与 github_ref/MediaCrawler/webui/src/components/console/Terminal.tsx 的关系：
// - 同样 4 类 tag + auto scroll + collapse；本实现去掉 cyber 主题，改为院内口语化的标题/按钮。

import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router-dom'
import { useWebSocket, type WsMessage } from '@/hooks/useWebSocket'
import styles from './Terminal.module.css'

type Severity = 'info' | 'success' | 'warning' | 'error'
type EventKey = 'progress' | 'field_hit' | 'sequence_conflict' | 'missing_field' | 'version_mismatch' | 'signature_missing' | 'other'

interface TerminalEntry {
  id: number
  ts: number
  eventKey: EventKey
  severity: Severity
  /** 业务行摘要（中文 + 字段 + 值）。 */
  summary: string
  /** 原始 payload，方便二次跳转。 */
  raw?: unknown
}

const SEVERITY_BY_EVENT: Record<EventKey, Severity> = {
  progress: 'info',
  field_hit: 'success',
  sequence_conflict: 'warning',
  missing_field: 'error',
  version_mismatch: 'warning',
  signature_missing: 'error',
  other: 'info',
}

let nextEntryId = 1

function formatTime(ts: number): string {
  const d = new Date(ts)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

function inferEventKey(payload: unknown): EventKey {
  if (!payload || typeof payload !== 'object') return 'other'
  const p = payload as Record<string, unknown>
  const event = typeof p.event === 'string' ? p.event : ''
  const diffType = typeof p.diff_type === 'string' ? p.diff_type : ''
  if (event === 'progress' || event === 'check_progress') return 'progress'
  if (event === 'hit' || event === 'field_hit') {
    if (diffType === 'sequence_conflict') return 'sequence_conflict'
    if (diffType === 'missing') return 'missing_field'
    if (diffType === 'version_mismatch') return 'version_mismatch'
    if (diffType === 'signature_missing') return 'signature_missing'
    return 'field_hit'
  }
  if (event === 'sequence_conflict') return 'sequence_conflict'
  if (event === 'missing_field') return 'missing_field'
  if (event === 'version_mismatch') return 'version_mismatch'
  if (event === 'signature_missing') return 'signature_missing'
  // 兜底：根据 diff_type 推断
  if (diffType === 'sequence_conflict') return 'sequence_conflict'
  if (diffType === 'missing') return 'missing_field'
  if (diffType === 'version_mismatch') return 'version_mismatch'
  if (diffType === 'signature_missing') return 'signature_missing'
  if (diffType) return 'field_hit'
  return 'other'
}

function summarize(payload: unknown, eventKey: EventKey): string {
  if (!payload || typeof payload !== 'object') return String(payload ?? '')
  const p = payload as Record<string, unknown>
  const field = typeof p.field === 'string' ? p.field : ''
  const subsystem = typeof p.subsystem === 'string' ? p.subsystem : ''
  const caseId = typeof p.case_id === 'string' ? p.case_id : ''
  const actual = typeof p.actual === 'string' ? p.actual : ''
  const expected = typeof p.expected === 'string' ? p.expected : ''
  const ruleId = typeof p.rule_id === 'string' ? p.rule_id : ''
  const message = typeof p.message === 'string' ? p.message : ''
  if (eventKey === 'progress') {
    const processed = typeof p.processed_cases === 'number' ? p.processed_cases : null
    const total = typeof p.total_cases === 'number' ? p.total_cases : null
    if (processed !== null && total !== null) {
      return `进度 ${processed}/${total} · ${message || '巡检中'}`
    }
    return message || '巡检进度'
  }
  const parts: string[] = []
  if (subsystem) parts.push(`[${subsystem}]`)
  if (caseId) parts.push(`病案号 ${caseId}`)
  if (field) parts.push(`字段 ${field}`)
  if (actual && expected) parts.push(`实际 "${actual}" / 建议 "${expected}"`)
  else if (actual) parts.push(`实际 "${actual}"`)
  else if (expected) parts.push(`建议 "${expected}"`)
  if (ruleId) parts.push(`规则 ${ruleId}`)
  return parts.join(' · ')
}

function entryFromMessage(msg: WsMessage<unknown>): TerminalEntry {
  const eventKey = inferEventKey(msg.data)
  return {
    id: nextEntryId++,
    ts: msg.receivedAt,
    eventKey,
    severity: SEVERITY_BY_EVENT[eventKey],
    summary: summarize(msg.data, eventKey),
    raw: msg.data,
  }
}

interface TerminalProps {
  /** 直接传 run_id 用于测试或父组件指定；缺省从 URL ?run_id= 读取。 */
  runId?: string
  /** 直接传 wsUrl 用于测试；缺省根据 runId 与 import.meta.env.VITE_WS_BASE_URL 拼装。 */
  wsUrl?: string
}

function buildWsUrl(runId: string, explicit?: string): string | null {
  if (explicit) return explicit
  if (!runId) return null
  const base = import.meta.env.VITE_WS_BASE_URL
  // 开发期默认走 /api/check/ws/{run_id}（vite.config.ts 已配置 /ws 代理到 ws://127.0.0.1:8080）
  // 直接传 /api/... 而不是 /ws/...，便于 vite 代理统一转发。
  if (base && typeof base === 'string' && base.length > 0) {
    return `${base.replace(/\/$/, '')}/api/check/ws/${encodeURIComponent(runId)}`
  }
  const protocol = typeof window !== 'undefined' && window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const host = typeof window !== 'undefined' ? window.location.host : '127.0.0.1:5173'
  // 同源直接走 /api 即可，由 vite proxy 落到 8080
  return `${protocol}//${host}/api/check/ws/${encodeURIComponent(runId)}`
}

export function Terminal({ runId, wsUrl }: TerminalProps) {
  const { t } = useTranslation(['common', 'console'])
  const [searchParams] = useSearchParams()
  const effectiveRunId = runId ?? searchParams.get('run_id') ?? ''
  const effectiveWsUrl = buildWsUrl(effectiveRunId, wsUrl)

  const [isCollapsed, setIsCollapsed] = useState(false)
  const [entries, setEntries] = useState<TerminalEntry[]>([])

  const { messages, status, reconnect } = useWebSocket<unknown>(effectiveWsUrl, {
    maxRetries: 5,
    initialRetryDelayMs: 5000,
    pingIntervalMs: 30_000,
  })

  // 把 WS 消息追加为 entries（增量追加，避免重置）
  useEffect(() => {
    if (messages.length === 0) return
    setEntries((prev) => {
      // 仅取比 prev 长度多的新消息
      const delta = messages.length - prev.length
      if (delta <= 0) return prev
      const newOnes = messages.slice(prev.length).map(entryFromMessage)
      return [...prev, ...newOnes]
    })
  }, [messages])

  const scrollRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (scrollRef.current && !isCollapsed) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [entries, isCollapsed])

  const statusLabel = useMemo(() => {
    if (effectiveWsUrl === null) return t('common:loading')
    return status.toUpperCase()
  }, [effectiveWsUrl, status, t])

  const handleClear = () => {
    setEntries([])
    // 不清 messages：让 messages 累计；用本地 entries 屏蔽；这样 ws 重连后还能继续
    // 但为简化，下次收到消息时根据 messages.length 重算 entries（保持一致）
  }

  return (
    <section
      className={`${styles.terminal} ${isCollapsed ? styles.terminalCollapsed : styles.terminalExpanded}`}
      aria-label={t('console:title')}
    >
      <header className={styles.header}>
        <div className={styles.headerLeft}>
          <div className={styles.dots} aria-hidden="true">
            <span className={`${styles.dot} ${styles.dotPink}`} />
            <span className={`${styles.dot} ${styles.dotOrange}`} />
            <span className={`${styles.dot} ${styles.dotGreen}`} />
          </div>
          <span className={styles.title}>{t('console:title')}</span>
        </div>
        <div className={styles.headerRight}>
          <span
            className={`${styles.statusBadge} ${
              status === 'open'
                ? styles.statusBadgeConnected
                : status === 'error'
                  ? styles.statusBadgeError
                  : styles.statusBadgeClosed
            }`}
          >
            <span
              className={`${styles.statusBadgeDot} ${
                status === 'open'
                  ? styles.statusBadgeDotOpen
                  : status === 'error'
                    ? styles.statusBadgeDotError
                    : styles.statusBadgeDotClosed
              }`}
            />
            <span>{statusLabel}</span>
          </span>
          <span className={styles.count}>{t('common:loading')} {entries.length}</span>
          <button
            type="button"
            className={styles.btn}
            onClick={reconnect}
            title={t('common:retry')}
            data-testid="terminal-reconnect"
          >
            {t('common:retry')}
          </button>
          <button
            type="button"
            className={`${styles.btn} ${styles.btnDanger}`}
            onClick={handleClear}
            disabled={entries.length === 0}
            data-testid="terminal-clear"
            title={t('common:close')}
          >
            {t('common:close')}
          </button>
          <button
            type="button"
            className={styles.btn}
            onClick={() => setIsCollapsed((v) => !v)}
            data-testid="terminal-collapse"
            title={isCollapsed ? t('common:retry') : t('common:close')}
          >
            {isCollapsed ? '▾' : '▴'}
          </button>
        </div>
      </header>

      {!isCollapsed && (
        <>
          <div ref={scrollRef} className={styles.content} data-testid="terminal-content">
            {entries.length === 0 ? (
              <div className={styles.empty} data-testid="terminal-empty">
                <div className={styles.emptyHint}>{t('console:empty')}</div>
                <div className={styles.emptySubHint}>
                  {effectiveRunId ? `run_id = ${effectiveRunId}` : t('common:loading')}
                </div>
              </div>
            ) : (
              <ul className={styles.entries} data-testid="terminal-entries">
                {entries.map((e) => (
                  <li key={e.id} className={styles.entry} data-testid={`terminal-entry-${e.eventKey}`}>
                    <span className={styles.entryTime}>{formatTime(e.ts)}</span>
                    <span
                      className={`${styles.entryTag} ${
                        e.severity === 'info'
                          ? styles.entryTagInfo
                          : e.severity === 'success'
                            ? styles.entryTagSuccess
                            : e.severity === 'warning'
                              ? styles.entryTagWarning
                              : styles.entryTagError
                      }`}
                      data-severity={e.severity}
                    >
                      {eventKeyLabel(e.eventKey, t)}
                    </span>
                    <span
                      className={`${styles.entryBody} ${
                        e.severity === 'info'
                          ? styles.entryBodyInfo
                          : e.severity === 'success'
                            ? styles.entryBodySuccess
                            : e.severity === 'warning'
                              ? styles.entryBodyWarning
                              : styles.entryBodyError
                      }`}
                    >
                      {e.summary || '—'}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <footer className={styles.footer}>
            <span className={styles.footerStatus}>{statusLabel}</span>
          </footer>
        </>
      )}
    </section>
  )
}

function eventKeyLabel(key: EventKey, t: (k: string) => string): string {
  switch (key) {
    case 'progress':
      return t('console:progress')
    case 'field_hit':
      return t('console:field_hit')
    case 'sequence_conflict':
      return t('console:sequence_conflict')
    case 'missing_field':
      return t('console:missing_field')
    case 'version_mismatch':
      return t('console:version_mismatch')
    case 'signature_missing':
      return t('console:signature_missing')
    default:
      return t('common:loading')
  }
}

export default Terminal