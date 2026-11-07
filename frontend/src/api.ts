// Typed client for the Undo API. The user token comes from the partner app (?token=...)
// or, on sandbox servers, from /sandbox/session.

export type Proposal = {
  id: string
  kind: 'recover' | 'escalate' | 'documents'
  title: string
  body: string
  status: 'pending' | 'approved' | 'executed' | 'rejected' | 'withdrawn'
  created_at: string
  decided_at: string | null
}

export type AuditEvent = {
  seq: number
  ts: string
  actor: 'user' | 'agent' | 'system' | 'recipient' | 'partner'
  kind: string
  summary: string
  detail: Record<string, unknown>
}

export type CaseState =
  | 'awaiting_approval'
  | 'return_requested'
  | 'awaiting_escalation_approval'
  | 'escalated'
  | 'awaiting_next_steps_approval'
  | 'documents_ready'
  | 'resolved'
  | 'cancelled'

export type Case = {
  id: string
  state: CaseState
  created_at: string
  updated_at: string
  user_message: string
  explanation: string
  amount: string
  amount_paise: number
  paid_at: string
  txn_id: string
  wrong_handle: string
  wrong_name: string
  intended_handle: string
  intended_name: string
  intended_label: string
  slip_kind: 'swap' | 'one_char'
  positions: number[]
  collect_request_id: string | null
  dispute_ref: string | null
  escalation_ref: string | null
  reminders: number
  next_followup_at: string | null
  closed_reason: string | null
  proposals: Proposal[]
  documents: CaseDocument[]
  events: AuditEvent[]
}

export type CaseDocument = {
  id: string
  kind: 'ombudsman_complaint' | 'legal_notice'
  title: string
  filename: string
  body: string
  created_at: string
}

export type CaseSummary = { id: string; state: CaseState; amount: string; created_at: string; wrong_handle: string }
export type Payment = { txn_id: string; paid_at: string; amount: string; to: string; handle: string; note: string }
export type Health = { ok: boolean; version: string; llm: string; sandbox: boolean }
export type OpenResult = { case: Case | null; reply: string; outcome: 'slip' | 'fraud' | 'not_found' | 'off_topic' | 'existing' }
export type CollectView = { request_id: string; amount_paise: number; note: string; status: string; reminders: number }
export type Notification = { case_id: string; title: string; body: string; at: string }

const TOKEN_KEY = 'undo.token'
let token: string | null = null

export function initToken(): string | null {
  const url = new URL(window.location.href)
  const fromUrl = url.searchParams.get('token')
  if (fromUrl) {
    token = fromUrl
    try {
      sessionStorage.setItem(TOKEN_KEY, fromUrl)
    } catch {
      /* storage unavailable: keep it in memory */
    }
    url.searchParams.delete('token') // keep the token out of history and screenshots
    window.history.replaceState(null, '', url.toString())
    return token
  }
  try {
    token = sessionStorage.getItem(TOKEN_KEY)
  } catch {
    token = null
  }
  return token
}

export function setToken(t: string | null) {
  token = t
  try {
    if (t) sessionStorage.setItem(TOKEN_KEY, t)
    else sessionStorage.removeItem(TOKEN_KEY)
  } catch {
    /* ignore */
  }
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function call<T>(path: string, init?: RequestInit, auth = true): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (auth && token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(path, { ...init, headers: { ...headers, ...(init?.headers as Record<string, string>) } })
  if (!res.ok) {
    let msg = `Something went wrong (${res.status})`
    try {
      const d = (await res.json()).detail
      if (typeof d === 'string') msg = d
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg)
  }
  return res.json() as Promise<T>
}

const post = { method: 'POST' }

export const api = {
  health: () => call<Health>('/api/health', undefined, false),
  payments: () => call<Payment[]>('/v1/me/payments'),
  cases: () => call<CaseSummary[]>('/v1/me/cases'),
  openCase: (message: string) => call<OpenResult>('/v1/me/cases', { ...post, body: JSON.stringify({ message }) }),
  getCase: (id: string) => call<Case>(`/v1/me/cases/${id}`),
  approve: (id: string) => call<Case>(`/v1/me/proposals/${id}/approve`, post),
  reject: (id: string) => call<Case>(`/v1/me/proposals/${id}/reject`, post),
  documentBlob: async (caseId: string, docId: string) => {
    const res = await fetch(`/v1/me/cases/${caseId}/documents/${docId}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (!res.ok) throw new ApiError(res.status, `Couldn’t download the document (${res.status})`)
    return res.blob()
  },
  // sandbox only
  sandboxSession: (user = 'priya') =>
    call<{ token: string; user: string; partner: string }>(
      '/sandbox/session',
      { ...post, body: JSON.stringify({ user, reset: false }) },
      false,
    ),
  sandboxReset: (user = 'priya') =>
    call<{ ok: boolean }>('/sandbox/reset', { ...post, body: JSON.stringify({ user }) }, false),
  recipient: (requestId: string) => call<CollectView>(`/sandbox/recipient/${requestId}`, undefined, false),
  recipientAct: (requestId: string, action: 'pay' | 'decline') =>
    call<CollectView>(`/sandbox/recipient/${requestId}/${action}`, post, false),
  fireFollowup: (caseId: string) => call<Case>(`/sandbox/cases/${caseId}/fire-followup`, post, false),
  escalationAnswer: (ref: string, outcome: 'refused' | 'reversed') =>
    call<unknown>(`/sandbox/escalations/${ref}/${outcome}`, post, false),
  notifications: (user: string) => call<Notification[]>(`/sandbox/notifications/${user}`, undefined, false),
}

// The phone preview simulates the API in the page, where file downloads are blocked.
export const isPreview = () => (globalThis as { undoPreview?: boolean }).undoPreview === true

export const isOpen = (s: CaseState) =>
  s !== 'resolved' && s !== 'cancelled'

export const timeIST = (iso: string) =>
  new Date(iso).toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', timeZone: 'Asia/Kolkata' })

export const dateIST = (iso: string) =>
  new Date(iso).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata' })

export const rupees = (paise: number) =>
  '₹' + (paise / 100).toLocaleString('en-IN', { maximumFractionDigits: 2 })

// ---------------- ops console (partner support staff) ----------------

export type OpsSummary = {
  open: number
  by_state: Record<string, number>
  needs_attention: number
  fraud_open: number
  failed_webhooks: number
  recovered: string
  recovery_rate: number | null
  oldest_open_hours: number | null
}
export type OpsCaseRow = {
  id: string
  state: CaseState
  user_id: string
  amount: string
  wrong_handle: string
  created_at: string
  age_hours: number
  needs_attention: boolean
  reminders: number
}
export type OpsTimer = { id: string; kind: string; status: string; due_at: string; attempts: number; last_error: string | null }
export type OpsHook = { id: string; type: string; status: string; attempts: number; last_error: string | null; created_at: string; case_id?: string; delivered_at?: string | null }
export type OpsCase = Case & { user_id: string; needs_attention: boolean; timers: OpsTimer[]; webhooks: OpsHook[] }
export type FraudReport = { id: string; user_id: string; message: string; status: string; assigned_to: string | null; resolution: string | null; created_at: string; age_minutes: number }

const OPS_KEY = 'undo.ops'
let opsToken: string | null = null

export function initOpsToken(): string | null {
  const url = new URL(window.location.href)
  const t = url.searchParams.get('token')
  if (t) {
    url.searchParams.delete('token')
    window.history.replaceState(null, '', url.toString())
    setOpsToken(t)
    return t
  }
  try {
    opsToken = sessionStorage.getItem(OPS_KEY)
  } catch {
    opsToken = null
  }
  return opsToken
}

export function setOpsToken(t: string | null) {
  opsToken = t
  try {
    if (t) sessionStorage.setItem(OPS_KEY, t)
    else sessionStorage.removeItem(OPS_KEY)
  } catch {
    /* ignore */
  }
}

async function ops<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(opsToken ? { Authorization: `Bearer ${opsToken}` } : {}) },
  })
  if (!res.ok) {
    let msg = `Something went wrong (${res.status})`
    try {
      const d = (await res.json()).detail
      if (typeof d === 'string') msg = d
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg)
  }
  return res.json() as Promise<T>
}

export const opsApi = {
  me: () => ops<{ staff: string; role: 'agent' | 'admin'; partner: string }>('/v1/ops/me'),
  summary: () => ops<OpsSummary>('/v1/ops/summary'),
  cases: (params: { state?: string; q?: string; attention?: boolean }) => {
    const sp = new URLSearchParams()
    if (params.state) sp.set('state', params.state)
    if (params.q) sp.set('q', params.q)
    if (params.attention) sp.set('attention', 'true')
    return ops<{ total: number; cases: OpsCaseRow[] }>(`/v1/ops/cases?${sp}`)
  },
  case: (id: string) => ops<OpsCase>(`/v1/ops/cases/${id}`),
  note: (id: string, text: string) => ops<OpsCase>(`/v1/ops/cases/${id}/notes`, { method: 'POST', body: JSON.stringify({ text }) }),
  retry: (id: string) => ops<OpsCase>(`/v1/ops/cases/${id}/retry`, { method: 'POST' }),
  close: (id: string, outcome: string, note: string) =>
    ops<OpsCase>(`/v1/ops/cases/${id}/close`, { method: 'POST', body: JSON.stringify({ outcome, note }) }),
  fraud: (status?: string) => ops<FraudReport[]>(`/v1/ops/fraud-reports${status ? `?status=${status}` : ''}`),
  updateFraud: (id: string, status: string, resolution?: string) =>
    ops<FraudReport>(`/v1/ops/fraud-reports/${id}`, { method: 'POST', body: JSON.stringify({ status, resolution }) }),
  webhooks: (status?: string) => ops<OpsHook[]>(`/v1/ops/webhooks${status ? `?status=${status}` : ''}`),
  redeliver: (id: string) => ops<{ id: string; delivered: boolean }>(`/v1/ops/webhooks/${id}/redeliver`, { method: 'POST' }),
  sandboxSession: (role: 'agent' | 'admin') =>
    fetch('/sandbox/ops-session', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role, staff: role === 'admin' ? 'asha@support' : 'ravi@support' }),
    }).then((r) => r.json() as Promise<{ token: string }>),
}
