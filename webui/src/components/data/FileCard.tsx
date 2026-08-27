// 命中清单 FileCard：单 subsystem 下的命中事件渲染 + 转工单按钮。
//
// 与 github_ref/MediaCrawler/webui/src/components/data/FileCard.tsx 的关系：
// - 同样 FileCard 容器 + Icon + Badge + 「转工单」按钮排版；
// - 改写为「病案号 / 字段 / 命中值 / 建议值 / 差异类型 / 严重程度」表格列；
// - 不依赖 lucide-react / shadcn-ui（项目未引入），纯 CSS Modules + 原生 button。

import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ticketsApi, type HitEvent, type TicketItem } from '@/lib/api'
import styles from './FileCard.module.css'

const DIFF_LABEL_KEY: Record<HitEvent['diff_type'], string> = {
  missing: 'data:diff_missing',
  alias_diff: 'data:diff_alias_diff',
  sequence_conflict: 'data:diff_sequence_conflict',
  signature_missing: 'data:diff_signature_missing',
  version_mismatch: 'data:diff_version_mismatch',
}

const SEVERITY_CLASS: Record<HitEvent['severity'], string> = {
  info: styles.severityInfo ?? '',
  warning: styles.severityWarning ?? '',
  error: styles.severityError ?? '',
  critical: styles.severityCritical ?? '',
}

interface FileCardProps {
  /** 当前 subsystem 名（如 emr_case首页），用于 badge 与工单归属。 */
  subsystem: string
  /** 单 subsystem 命中事件列表（来自 hitsApi.bySubsystem）。 */
  hits: HitEvent[]
  /** 命中行 cap，超过会折叠并显示「展开更多」。 */
  maxRows?: number
  /** 工单创建成功回调（父组件可读 ticket_id 跳转）。 */
  onTicketCreated?: (ticketId: string, caseId: string) => void
}

export function FileCard({ subsystem, hits, maxRows = 50, onTicketCreated }: FileCardProps) {
  const { t } = useTranslation(['common', 'data'])
  const [expanded, setExpanded] = useState(false)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [createdTicketId, setCreatedTicketId] = useState<string | null>(null)

  const visible = expanded ? hits : hits.slice(0, maxRows)
  const hiddenCount = Math.max(0, hits.length - maxRows)

  const caseId = hits[0]?.case_id ?? ''

  const handleCreateTicket = async () => {
    if (creating || hits.length === 0) return
    setCreating(true)
    setError(null)
    try {
      const items: TicketItem[] = hits.map((h) => ({
        field: h.field,
        diff_type: h.diff_type,
        severity: h.severity,
        rule_id: h.rule_id,
        actual: h.actual,
        expected: h.expected,
      }))
      const first = hits[0]
      const resp = await ticketsApi.confirm({
        run_id: first.run_id,
        case_id: first.case_id,
        items,
        department: first.subsystem,
      })
      setCreatedTicketId(resp.ticket_id)
      onTicketCreated?.(resp.ticket_id, first.case_id)
    } catch (err) {
      const detail =
        err && typeof err === 'object' && 'message' in err
          ? String((err as { message?: string }).message ?? t('common:error'))
          : t('common:error')
      setError(detail)
    } finally {
      setCreating(false)
    }
  }

  return (
    <article
      className={styles.card}
      data-testid="file-card"
      data-subsystem={subsystem}
      data-hit-count={hits.length}
    >
      <header className={styles.header}>
        <div className={styles.headerLeft}>
          <span className={styles.subsystemBadge} data-testid="file-card-subsystem">
            {subsystem}
          </span>
          <span className={styles.count} data-testid="file-card-count">
            {t('data:hit_count', { count: hits.length })}
          </span>
        </div>
        <div className={styles.headerRight}>
          {createdTicketId ? (
            <span className={styles.createdBadge} data-testid="file-card-ticket-created">
              {t('data:ticket_id')} {createdTicketId}
            </span>
          ) : (
            <button
              type="button"
              className={styles.transferBtn}
              onClick={handleCreateTicket}
              disabled={creating || hits.length === 0}
              data-testid="file-card-transfer-btn"
            >
              {creating ? t('data:creating') : t('data:transfer_ticket')}
            </button>
          )}
        </div>
      </header>

      {error && (
        <div className={styles.error} role="alert" data-testid="file-card-error">
          {error}
        </div>
      )}

      <table className={styles.table} data-testid="file-card-table">
        <thead>
          <tr>
            <th>{t('data:case_id')}</th>
            <th>{t('data:field')}</th>
            <th>{t('data:actual')}</th>
            <th>{t('data:expected')}</th>
            <th>{t('data:diff_type')}</th>
            <th>{t('data:severity')}</th>
          </tr>
        </thead>
        <tbody>
          {visible.map((hit, idx) => (
            <tr
              key={`${hit.run_id}-${hit.case_id}-${hit.field}-${hit.rule_id}-${idx}`}
              title={`rule_id: ${hit.rule_id}`}
              data-testid="file-card-row"
            >
              <td className={styles.monoCell}>{hit.case_id}</td>
              <td>{hit.field}</td>
              <td className={styles.monoCell}>{hit.actual || '—'}</td>
              <td className={styles.monoCell}>{hit.expected || '—'}</td>
              <td>
                <span className={styles.diffTag}>{t(DIFF_LABEL_KEY[hit.diff_type])}</span>
              </td>
              <td>
                <span className={`${styles.severityTag} ${SEVERITY_CLASS[hit.severity]}`}>
                  {t(`data:severity_${hit.severity}`)}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {hiddenCount > 0 && !expanded && (
        <footer className={styles.footer}>
          <button
            type="button"
            className={styles.expandBtn}
            onClick={() => setExpanded(true)}
            data-testid="file-card-expand"
          >
            {t('data:expand_more', { count: hiddenCount })}
          </button>
        </footer>
      )}

      {expanded && hits.length > maxRows && (
        <footer className={styles.footer}>
          <button
            type="button"
            className={styles.expandBtn}
            onClick={() => setExpanded(false)}
            data-testid="file-card-collapse"
          >
            {t('data:collapse')}
          </button>
        </footer>
      )}

      {hits.length === 0 && (
        <div className={styles.empty} data-testid="file-card-empty">
          {t('data:no_hits')}
        </div>
      )}

      {caseId && (
        <div className={styles.caseIdHint} data-testid="file-card-case-id">
          {t('data:case_id_label')} <code>{caseId}</code>
        </div>
      )}
    </article>
  )
}

export default FileCard
