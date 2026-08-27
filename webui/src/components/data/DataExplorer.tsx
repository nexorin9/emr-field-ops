// 命中清单 DataExplorer：
// - 拉 /api/hits/{run_id} 拿到 subsystem 摘要；
// - 按 subsystem 切 Tab；
// - 每个 Tab 用 FileCard 渲染该 subsystem 下的命中事件（拉 /api/hits/{run_id}/{subsystem}）；
// - 提供「全部」Tab 用于跨子系统汇总。
//
// 与 github_ref/MediaCrawler/webui/src/components/data/DataExplorer.tsx 的关系：
// - 同样 useQuery 拉数据 + Tabs 切分 + FileCard 卡片网格；
// - 改写为 EMR 业务：subsystem 维度（病案首页 / 知情同意 / 医嘱 / 护理）+ 「转工单」按钮；
// - 不依赖 zustand / lucide-react / shadcn-ui（项目未引入），纯 useState + useEffect + CSS Modules。

import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router-dom'
import { hitsApi, type HitEvent } from '@/lib/api'
import { FileCard } from './FileCard'
import styles from './DataExplorer.module.css'

interface SubsystemSummary {
  subsystem: string
  line_count: number
  bytes: number
}

interface SubsystemDetail {
  subsystem: string
  hits: HitEvent[]
  loading: boolean
  error: string | null
}

interface DataExplorerProps {
  /** 直接传 run_id 用于测试或父组件指定；缺省从 URL ?run_id= 读取。 */
  runId?: string
  /** 测试桩：替换默认 hitsApi.list / hitsApi.bySubsystem。 */
  fetcher?: {
    list: (runId: string) => Promise<{ subsystems: SubsystemSummary[] }>
    bySubsystem: (runId: string, subsystem: string) => Promise<{ lines: HitEvent[] }>
  }
}

const SUBSYSTEM_LABEL_KEY: Record<string, string> = {
  'emr_case首页': 'data:subsystem_case_header',
  'emr_consent': 'data:subsystem_consent',
  'emr_order': 'data:subsystem_order',
  'emr_nursing': 'data:subsystem_nursing',
}

function defaultFetcher() {
  return {
    list: hitsApi.list,
    bySubsystem: hitsApi.bySubsystem,
  }
}

export function DataExplorer({ runId, fetcher }: DataExplorerProps) {
  const { t } = useTranslation(['common', 'data', 'nav'])
  const [searchParams] = useSearchParams()
  const effectiveRunId = runId ?? searchParams.get('run_id') ?? ''

  const [summaries, setSummaries] = useState<SubsystemSummary[]>([])
  const [listLoading, setListLoading] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
  const [activeTab, setActiveTab] = useState<string>('all')
  const [details, setDetails] = useState<Record<string, SubsystemDetail>>({})

  const api = fetcher ?? defaultFetcher()

  // 拉 subsystem 摘要
  useEffect(() => {
    if (!effectiveRunId) {
      setSummaries([])
      setDetails({})
      return
    }
    let cancelled = false
    setListLoading(true)
    setListError(null)
    api
      .list(effectiveRunId)
      .then((resp) => {
        if (cancelled) return
        setSummaries(resp.subsystems ?? [])
        // 默认激活：行数最多的子系统；若没有则 all
        const sorted = [...(resp.subsystems ?? [])].sort((a, b) => b.line_count - a.line_count)
        if (sorted.length > 0) {
          setActiveTab((prev) => (prev === 'all' ? sorted[0].subsystem : prev))
        } else {
          setActiveTab('all')
        }
      })
      .catch((err) => {
        if (cancelled) return
        const msg =
          err && typeof err === 'object' && 'message' in err
            ? String((err as { message?: string }).message ?? t('common:error'))
            : t('common:error')
        setListError(msg)
      })
      .finally(() => {
        if (!cancelled) setListLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [effectiveRunId, api, t])

  // 当前激活 subsystem（all / 具体 subsystem）
  const visibleSubsystems = useMemo(() => {
    if (activeTab === 'all') return summaries.map((s) => s.subsystem)
    return summaries.map((s) => s.subsystem).filter((s) => s === activeTab)
  }, [summaries, activeTab])

  // 拉每个可见 subsystem 的明细（懒加载 + 缓存）
  useEffect(() => {
    if (!effectiveRunId) return
    visibleSubsystems.forEach((subsystem) => {
      setDetails((prev) => {
        if (prev[subsystem]?.hits || prev[subsystem]?.loading) return prev
        return {
          ...prev,
          [subsystem]: { subsystem, hits: [], loading: true, error: null },
        }
      })
      api
        .bySubsystem(effectiveRunId, subsystem)
        .then((resp) => {
          setDetails((prev) => ({
            ...prev,
            [subsystem]: {
              subsystem,
              hits: resp.lines ?? [],
              loading: false,
              error: null,
            },
          }))
        })
        .catch((err) => {
          const msg =
            err && typeof err === 'object' && 'message' in err
              ? String((err as { message?: string }).message ?? t('common:error'))
              : t('common:error')
          setDetails((prev) => ({
            ...prev,
            [subsystem]: { subsystem, hits: [], loading: false, error: msg },
          }))
        })
    })
  }, [effectiveRunId, visibleSubsystems, api, t])

  const totalHits = useMemo(
    () => summaries.reduce((acc, s) => acc + s.line_count, 0),
    [summaries],
  )

  if (!effectiveRunId) {
    return (
      <main className={styles.page} data-testid="data-explorer">
        <div className={styles.empty} data-testid="data-explorer-no-run">
          <h1>{t('nav:data')}</h1>
          <p>{t('data:no_run_id_hint')}</p>
        </div>
      </main>
    )
  }

  return (
    <main className={styles.page} data-testid="data-explorer">
      <header className={styles.header}>
        <div className={styles.headerLeft}>
          <h1 className={styles.title}>{t('nav:data')}</h1>
          <span className={styles.runIdBadge} data-testid="data-explorer-run-id">
            {effectiveRunId}
          </span>
          <span className={styles.totalBadge} data-testid="data-explorer-total">
            {t('data:hit_count', { count: totalHits })}
          </span>
        </div>
        <div className={styles.headerRight}>
          <button
            type="button"
            className={styles.refreshBtn}
            onClick={() => {
              setDetails({})
              setSummaries([])
            }}
            data-testid="data-explorer-refresh"
          >
            {t('common:retry')}
          </button>
        </div>
      </header>

      {listLoading && summaries.length === 0 && (
        <div className={styles.loading} data-testid="data-explorer-loading">
          {t('common:loading')}
        </div>
      )}

      {listError && (
        <div className={styles.error} role="alert" data-testid="data-explorer-error">
          {listError}
        </div>
      )}

      {summaries.length > 0 && (
        <nav className={styles.tabs} data-testid="data-explorer-tabs">
          <button
            type="button"
            className={`${styles.tab} ${activeTab === 'all' ? styles.tabActive : ''}`}
            onClick={() => setActiveTab('all')}
            data-testid="data-explorer-tab-all"
          >
            {t('data:tab_all')} ({summaries.length})
          </button>
          {summaries
            .slice()
            .sort((a, b) => b.line_count - a.line_count)
            .map((s) => {
              const labelKey = SUBSYSTEM_LABEL_KEY[s.subsystem]
              const label = labelKey ? t(labelKey) : s.subsystem
              return (
                <button
                  key={s.subsystem}
                  type="button"
                  className={`${styles.tab} ${activeTab === s.subsystem ? styles.tabActive : ''}`}
                  onClick={() => setActiveTab(s.subsystem)}
                  data-testid={`data-explorer-tab-${s.subsystem}`}
                >
                  {label} ({s.line_count})
                </button>
              )
            })}
        </nav>
      )}

      {summaries.length === 0 && !listLoading && !listError && (
        <div className={styles.empty} data-testid="data-explorer-no-data">
          <p>{t('data:no_data')}</p>
        </div>
      )}

      <section className={styles.cards} data-testid="data-explorer-cards">
        {visibleSubsystems.map((subsystem) => {
          const detail = details[subsystem]
          if (!detail) return null
          if (detail.loading) {
            return (
              <div
                key={subsystem}
                className={styles.cardLoading}
                data-testid={`data-explorer-card-loading-${subsystem}`}
              >
                {t('common:loading')} {subsystem}
              </div>
            )
          }
          if (detail.error) {
            return (
              <div
                key={subsystem}
                className={styles.cardError}
                role="alert"
                data-testid={`data-explorer-card-error-${subsystem}`}
              >
                {subsystem}: {detail.error}
              </div>
            )
          }
          return (
            <FileCard
              key={subsystem}
              subsystem={subsystem}
              hits={detail.hits}
              onTicketCreated={(ticketId, caseId) => {
                // eslint-disable-next-line no-console
                console.info('[DataExplorer] ticket created', { ticketId, caseId, subsystem })
              }}
            />
          )
        })}
      </section>
    </main>
  )
}

export default DataExplorer
