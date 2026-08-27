// 环境门检测 hook：
// - 调 GET /api/env/check 拿到 4 项检测结果（emr_field_source / disk / port_8080 / backend_alive）
// - 暴露 recheck() 给上层组件「重新检测」按钮触发
// - localStorage key = emr_env_check_skipped 用于「跳过检测」入口
// - 与源仓库 github_ref/MediaCrawler/webui/src/lib/useCrawler.ts 的关系：
//   - 同样的 React state + 异步拉取模式；
//   - 改写为单次快照（无轮询），符合环境门一次扫描的语义。
//
// 触发时刻（spec §3 工作闭环）：
// - 用户首次进入 /env 页面 → useEffect 立刻拉一次；
// - 用户点「重新检测」按钮 → 调 recheck() 重拉；
// - 用户点「跳过检测」按钮 → 写 localStorage + 切路由。

import { useCallback, useEffect, useState } from 'react'
import { envApi, type EnvCheckItem, type EnvCheckResponse } from '@/lib/api'

export type EnvCheckStatus = 'idle' | 'checking' | 'success' | 'error'

export interface UseEnvCheckOptions {
  /** 是否在挂载时自动拉一次（默认 true） */
  autoRun?: boolean
  /** 测试桩：替换默认 envApi.check */
  fetcher?: () => Promise<EnvCheckResponse>
}

export interface UseEnvCheckReturn {
  status: EnvCheckStatus
  items: EnvCheckItem[]
  /** 整体 success 字段（与 items 一起返回） */
  success: boolean
  recheck: () => Promise<void>
  skipCheck: () => void
  /** 「跳过检测」是否生效（从 localStorage 读取） */
  isSkipped: boolean
}

export const ENV_CHECK_SKIP_KEY = 'emr_env_check_skipped'

export function isEnvCheckSkipped(): boolean {
  try {
    return localStorage.getItem(ENV_CHECK_SKIP_KEY) === 'true'
  } catch {
    return false
  }
}

export function clearEnvCheckSkip(): void {
  try {
    localStorage.removeItem(ENV_CHECK_SKIP_KEY)
  } catch {
    // ignore
  }
}

function defaultFetcher() {
  return envApi.check()
}

export function useEnvCheck(options: UseEnvCheckOptions = {}): UseEnvCheckReturn {
  const { autoRun = true, fetcher } = options

  const [status, setStatus] = useState<EnvCheckStatus>('idle')
  const [items, setItems] = useState<EnvCheckItem[]>([])
  const [success, setSuccess] = useState<boolean>(false)
  const [isSkipped, setIsSkipped] = useState<boolean>(false)

  const api = fetcher ?? defaultFetcher

  const runCheck = useCallback(async () => {
    setStatus('checking')
    setItems([])
    setSuccess(false)
    try {
      const resp = await api()
      setItems(resp.items ?? [])
      setSuccess(Boolean(resp.success))
      setStatus(resp.success ? 'success' : 'error')
    } catch {
      setItems([])
      setSuccess(false)
      setStatus('error')
    }
  }, [api])

  useEffect(() => {
    setIsSkipped(isEnvCheckSkipped())
    if (autoRun) {
      void runCheck()
    }
    // 只在挂载时跑一次；runCheck 由 recheck() 手动触发。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const recheck = useCallback(async () => {
    await runCheck()
  }, [runCheck])

  const skipCheck = useCallback(() => {
    try {
      localStorage.setItem(ENV_CHECK_SKIP_KEY, 'true')
    } catch {
      // ignore
    }
    setIsSkipped(true)
  }, [])

  return {
    status,
    items,
    success,
    recheck,
    skipCheck,
    isSkipped,
  }
}

export default useEnvCheck