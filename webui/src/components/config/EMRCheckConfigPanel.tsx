// 院内巡检配置面板：4 子系统 / SSO 类型 / 巡检类型 / 时间窗 / 关键词 / 主键 实时校验。
// 起始调用 api.startCheck；成功携带 run_id 跳转 /console。
// 停止调用 api.stopCheck；loading / error 内置；非运行态才允许编辑。

import { useCallback, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { api, type StartCheckRequest } from '@/lib/api'
import { parseEmrIds } from '@/lib/emrIdParser'
import styles from './EMRCheckConfigPanel.module.css'

type CheckType = 'detail' | 'search' | 'creator'
type SsoType = 'his_account' | 'emr_cookie' | 'staff_sso'

interface SubsystemOption {
  value: string
  label: string
  hint: string
}

const SUBSYSTEMS: SubsystemOption[] = [
  {
    value: 'emr_case首页',
    label: '病案首页',
    hint: '出院主诊断 / 时间序 / 版本号',
  },
  {
    value: 'emr_consent',
    label: '知情同意书',
    hint: '签字 / 有效期 / 补签重排',
  },
  {
    value: 'emr_order',
    label: '医嘱',
    hint: '医嘱时间 / 签字 / 诊断口径',
  },
  {
    value: 'emr_nursing',
    label: '护理记录',
    hint: '体温缺项 / 生命体征逆序',
  },
]

const CHECK_TYPES: Array<{ value: CheckType; label: string }> = [
  { value: 'detail', label: '按主键核对（粘病案号 / 住院号等）' },
  { value: 'search', label: '按关键词检索' },
  { value: 'creator', label: '按工号核对' },
]

const SSO_TYPES: Array<{ value: SsoType; label: string }> = [
  { value: 'his_account', label: 'HIS 账号' },
  { value: 'emr_cookie', label: 'EMR Cookie' },
  { value: 'staff_sso', label: '工号 SSO' },
]

interface Props {
  /** 来自 /env 门检测后的预设账号类型；非必填 */
  defaultSsoType?: SsoType
}

export function EMRCheckConfigPanel({ defaultSsoType = 'staff_sso' }: Props) {
  const { t } = useTranslation('config')
  const navigate = useNavigate()

  const [subsystems, setSubsystems] = useState<string[]>(['emr_case首页'])
  const [ssoType, setSsoType] = useState<SsoType>(defaultSsoType)
  const [checkType, setCheckType] = useState<CheckType>('detail')
  const [timeStart, setTimeStart] = useState('')
  const [timeEnd, setTimeEnd] = useState('')
  const [keywords, setKeywords] = useState('')
  const [idsText, setIdsText] = useState('')

  const [isStarting, setIsStarting] = useState(false)
  const [isStopping, setIsStopping] = useState(false)
  const [runningRunId, setRunningRunId] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const isRunning = runningRunId !== null
  const formDisabled = isStarting || isStopping || isRunning

  const toggleSubsystem = useCallback((value: string) => {
    setSubsystems((prev) =>
      prev.includes(value) ? prev.filter((s) => s !== value) : [...prev, value],
    )
  }, [])

  // 实时解析主键列表：合法项标青、不合法项标橙，并汇总摘要。
  const parsedIds = useMemo(() => parseEmrIds(idsText), [idsText])
  const validIds = useMemo(() => parsedIds.filter((p) => p.isValid), [parsedIds])
  const invalidIds = useMemo(() => parsedIds.filter((p) => !p.isValid), [parsedIds])
  const inferredType = useMemo(() => {
    if (validIds.length === 0) return null
    const counter = new Map<string, number>()
    for (const item of validIds) {
      counter.set(item.type, (counter.get(item.type) ?? 0) + 1)
    }
    let max = 0
    let chosen: string | null = null
    for (const [k, v] of counter) {
      if (v > max) {
        max = v
        chosen = k
      }
    }
    return chosen
  }, [validIds])

  const handleStart = useCallback(async () => {
    setErrorMsg(null)
    if (subsystems.length === 0) {
      setErrorMsg('请至少勾选 1 个子系统')
      return
    }
    if (checkType === 'detail' && validIds.length === 0) {
      setErrorMsg('按主键核对模式下至少需要 1 个合法主键')
      return
    }
    setIsStarting(true)
    try {
      const body: StartCheckRequest = {
        subsystems,
        check_type: checkType,
        sso_type: ssoType,
      }
      if (timeStart && timeEnd) {
        body.time_window = { start: timeStart, end: timeEnd }
      }
      if (checkType === 'search') {
        const kws = keywords
          .split(/[,，;；\s]+/)
          .map((k) => k.trim())
          .filter(Boolean)
        if (kws.length > 0) body.keywords = kws
      }
      if (checkType === 'detail') {
        body.ids = validIds.map((p) => p.id)
      }
      if (checkType === 'creator' && validIds.length > 0) {
        // 创作者模式只取 staff_id 类主键；其它类型在 UI 层让用户改。
        const staffOnly = validIds.filter((p) => p.type === 'staff_id').map((p) => p.id)
        body.ids = staffOnly
        if (staffOnly.length === 0) {
          setErrorMsg('按工号核对模式下需要至少 1 个合法工号（D 开头 4–8 位数字）')
          setIsStarting(false)
          return
        }
      }
      const result = await api.checkApi.start(body)
      setRunningRunId(result.run_id)
      navigate(`/console?run_id=${encodeURIComponent(result.run_id)}`)
    } catch (err) {
      const msg = err && typeof err === 'object' && 'message' in err ? String((err as { message?: unknown }).message) : '启动失败'
      setErrorMsg(msg || '启动失败')
    } finally {
      setIsStarting(false)
    }
  }, [subsystems, ssoType, checkType, timeStart, timeEnd, keywords, validIds, navigate])

  const handleStop = useCallback(async () => {
    if (!runningRunId) return
    setIsStopping(true)
    setErrorMsg(null)
    try {
      await api.checkApi.stop(runningRunId)
      setRunningRunId(null)
    } catch (err) {
      const msg = err && typeof err === 'object' && 'message' in err ? String((err as { message?: unknown }).message) : '停止失败'
      setErrorMsg(msg || '停止失败')
    } finally {
      setIsStopping(false)
    }
  }, [runningRunId])

  return (
    <div className={styles.panel} role="region" aria-label="巡检配置">
      <header className={styles.header}>
        <h2>{t('title')}</h2>
        {isRunning ? <span className={styles.runningBadge}>{t('running')} · {runningRunId}</span> : null}
      </header>

      <section className={styles.section}>
        <div className={styles.sectionTitle}>{t('subsystems')}</div>
        <div className={styles.subsystemGrid}>
          {SUBSYSTEMS.map((sub) => {
            const checked = subsystems.includes(sub.value)
            return (
              <label
                key={sub.value}
                className={`${styles.subsystemCard} ${checked ? styles.subsystemCardChecked : ''}`}
                data-testid={`subsystem-${sub.value}`}
              >
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={formDisabled}
                  onChange={() => toggleSubsystem(sub.value)}
                />
                <span className={styles.subsystemLabel}>{sub.label}</span>
                <span className={styles.subsystemHint}>{sub.hint}</span>
              </label>
            )
          })}
        </div>
      </section>

      <section className={styles.section}>
        <div className={styles.twoColumn}>
          <div>
            <label className={styles.fieldLabel} htmlFor="sso-type">{t('sso_type')}</label>
            <select
              id="sso-type"
              className={styles.select}
              value={ssoType}
              disabled={formDisabled}
              onChange={(e) => setSsoType(e.target.value as SsoType)}
            >
              {SSO_TYPES.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className={styles.fieldLabel} htmlFor="check-type">{t('check_type')}</label>
            <select
              id="check-type"
              className={styles.select}
              value={checkType}
              disabled={formDisabled}
              onChange={(e) => setCheckType(e.target.value as CheckType)}
            >
              {CHECK_TYPES.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </select>
          </div>
        </div>
      </section>

      <section className={styles.section}>
        <div className={styles.fieldLabel}>{t('time_window')}</div>
        <div className={styles.twoColumn}>
          <input
            type="date"
            className={styles.input}
            value={timeStart}
            disabled={formDisabled}
            onChange={(e) => setTimeStart(e.target.value)}
            aria-label="起始日期"
          />
          <input
            type="date"
            className={styles.input}
            value={timeEnd}
            disabled={formDisabled}
            onChange={(e) => setTimeEnd(e.target.value)}
            aria-label="截止日期"
          />
        </div>
      </section>

      {checkType === 'search' && (
        <section className={styles.section}>
          <label className={styles.fieldLabel} htmlFor="keywords">{t('keywords')}</label>
          <input
            id="keywords"
            type="text"
            className={styles.input}
            value={keywords}
            disabled={formDisabled}
            onChange={(e) => setKeywords(e.target.value)}
            placeholder="如：肺炎、择期手术、待复核"
          />
        </section>
      )}

      <section className={styles.section}>
        <label className={styles.fieldLabel} htmlFor="ids-textarea">
          {checkType === 'creator' ? '工号（每行 1 个，例 D12345）' : '主键（每行 1 个）'}
        </label>
        <textarea
          id="ids-textarea"
          data-testid="ids-textarea"
          className={styles.textarea}
          rows={4}
          value={idsText}
          disabled={formDisabled}
          onChange={(e) => setIdsText(e.target.value)}
          placeholder={t('ids_placeholder') ?? ''}
        />
        <div className={styles.idSummary}>
          <span className={styles.idSummaryOk}>
            合法 {validIds.length}
          </span>
          {invalidIds.length > 0 && (
            <span className={styles.idSummaryBad}>
              不合法 {invalidIds.length}
            </span>
          )}
          {inferredType && (
            <span className={styles.idSummaryType}>识别为 {inferredType}</span>
          )}
        </div>
        {parsedIds.length > 0 && (
          <ul className={styles.idTokenList} data-testid="id-token-list">
            {parsedIds.map((p, idx) => (
              <li
                key={`${p.raw}-${idx}`}
                className={p.isValid ? styles.idTokenOk : styles.idTokenBad}
                title={p.raw}
              >
                <span className={styles.idTokenType}>{p.type}</span>
                <span className={styles.idTokenValue}>{p.id}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {errorMsg && (
        <div className={styles.errorBox} role="alert">
          {errorMsg}
        </div>
      )}

      <footer className={styles.footer}>
        {isRunning ? (
          <button
            type="button"
            data-testid="stop-btn"
            className={`${styles.btn} ${styles.btnStop}`}
            onClick={handleStop}
            disabled={isStopping}
          >
            {isStopping ? '停止中…' : t('stop')}
          </button>
        ) : (
          <button
            type="button"
            data-testid="start-btn"
            className={`${styles.btn} ${styles.btnStart}`}
            onClick={handleStart}
            disabled={isStarting}
          >
            {isStarting ? '启动中…' : t('start')}
          </button>
        )}
      </footer>
    </div>
  )
}

export default EMRCheckConfigPanel
