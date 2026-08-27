// 浏览器端 API 客户端。
// 用原生 fetch + 单一 baseURL，开发期由 vite.config.ts 把 /api 代理到 http://127.0.0.1:8080。
// 不绑定 axios；保持依赖最小。响应统一解 .data 字段（与后端 Pydantic 模型的 orjson 序列化对齐）。

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '/api'

export type CheckStatus = 'idle' | 'running' | 'stopping' | 'done' | 'partial_fail' | 'cancelled' | 'error'

export interface StartCheckRequest {
  subsystems: string[]
  check_type: 'detail' | 'search' | 'creator'
  time_window?: { start: string; end: string }
  keywords?: string[]
  ids?: string[]
  sso_type?: string
}

export interface RunConfig {
  run_id: string
  status: CheckStatus
  started_at: string
  finished_at?: string | null
  total_cases: number
  processed_cases: number
  hit_count: number
  ticket_count: number
}

export interface HitEvent {
  run_id: string
  ts: string
  subsystem: string
  case_id: string
  field: string
  actual: string
  expected: string
  diff_type: 'missing' | 'alias_diff' | 'sequence_conflict' | 'signature_missing' | 'version_mismatch'
  rule_id: string
  severity: 'info' | 'warning' | 'error' | 'critical'
}

export interface TicketItem {
  field: string
  diff_type: string
  severity: string
  rule_id: string
  actual: string
  expected: string
}

export interface Ticket {
  ticket_id: string
  run_id: string
  case_id: string
  department?: string
  owner_doctor_id?: string
  items: TicketItem[]
  status: 'pending' | 'confirmed' | 'rejected' | 'written_back'
  created_at: string
  confirmed_by?: string | null
  confirmed_at?: string | null
}

export interface EnvCheckItem {
  name: string
  status: 'ok' | 'warn' | 'error'
  message: string
}

export interface EnvCheckResponse {
  success: boolean
  items: EnvCheckItem[]
}

export interface ApiError {
  status: number
  message: string
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${BASE_URL}${path}`
  const res = await fetch(url, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers ?? {}),
    },
  })
  if (!res.ok) {
    let detail = ''
    try {
      const body = (await res.json()) as { detail?: string }
      detail = body.detail ?? ''
    } catch {
      // ignore parse error
    }
    const err: ApiError = { status: res.status, message: detail || res.statusText }
    throw err
  }
  // 204 No Content
  if (res.status === 204) return undefined as T
  const data = (await res.json()) as { data: T } | T
  if (data && typeof data === 'object' && 'data' in (data as Record<string, unknown>)) {
    return (data as { data: T }).data
  }
  return data as T
}

export const checkApi = {
  start: (body: StartCheckRequest) =>
    request<{ run_id: string }>('/check/start', { method: 'POST', body: JSON.stringify(body) }),
  stop: (runId: string) => request<{ ok: true }>(`/check/stop/${encodeURIComponent(runId)}`, { method: 'POST' }),
  getStatus: (runId: string) => request<RunConfig>(`/check/status/${encodeURIComponent(runId)}`),
}

export const hitsApi = {
  list: (runId: string) =>
    request<{ subsystems: Array<{ subsystem: string; line_count: number; bytes: number }> }>(
      `/hits/${encodeURIComponent(runId)}`,
    ),
  bySubsystem: (runId: string, subsystem: string) =>
    request<{ lines: HitEvent[] }>(`/hits/${encodeURIComponent(runId)}/${encodeURIComponent(subsystem)}`),
}

export const ticketsApi = {
  confirm: (ticket: { run_id: string; case_id: string; items: TicketItem[]; department?: string; owner_doctor_id?: string }) =>
    request<{ ticket_id: string }>('/tickets/confirm', {
      method: 'POST',
      body: JSON.stringify(ticket),
    }),
  reject: (ticketId: string, reason?: string) =>
    request<{ ok: true }>('/tickets/reject', {
      method: 'POST',
      body: JSON.stringify({ ticket_id: ticketId, reason }),
    }),
  exportTickets: (runId: string, format: 'csv' | 'json' | 'all' = 'all') =>
    request<{ download_urls: { csv?: string; json?: string } }>(`/tickets/export`, {
      method: 'POST',
      body: JSON.stringify({ run_id: runId, format }),
    }),
}

export const envApi = {
  check: () => request<EnvCheckResponse>('/env/check'),
}

export const api = { checkApi, hitsApi, ticketsApi, envApi }
export default api