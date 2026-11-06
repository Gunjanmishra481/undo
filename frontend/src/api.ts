// Thin typed client for the Undo API.

export type Proposal = {
  id: string
  kind: 'recover' | 'escalate'
  title: string
  body: string
  status: 'pending' | 'approved' | 'executed' | 'rejected' | 'withdrawn'
  created_at: string
  decided_at: string | null
}

export type AuditEvent = {
  seq: number
  ts: string
  actor: 'user' | 'agent' | 'system' | 'recipient'
  kind: string
  summary: string
  detail: Record<string, unknown>
}

export type CaseState =
  | 'awaiting_approval'
  | 'return_requested'
  | 'awaiting_escalation_approval'
  | 'escalated'
  | 'resolved'
  | 'cancelled'

export type Case = {
  id: string
  state: CaseState
  created_at: string
  user_message: string
  explanation: string
  amount: string
  wrong_number: string
  wrong_name: string
  intended_number: string
  intended_name: string
  intended_relation: string
  slip_kind: 'swap' | 'one_digit'
  recipient_url: string
  return_link_url: string | null
  dispute_ref: string | null
  followups: number
  proposals: Proposal[]
  events: AuditEvent[]
  followup_due_at?: number | null
}

export type Payment = { id: string; created_at: string; amount: string; to: string; number: string; note: string }

export type Health = { ok: boolean; llm: string; payments: string; workflow: string; followup_seconds: number }

export type RecipientView = {
  amount: string
  sent_on: string
  case_id: string
  state: CaseState
  requested: boolean
  returned: boolean
  pay_url: string | null
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  })
  if (!res.ok) {
    let msg = `${res.status}`
    try {
      msg = (await res.json()).detail ?? msg
    } catch {
      /* not JSON */
    }
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg))
  }
  return res.json() as Promise<T>
}

export const api = {
  health: () => call<Health>('/api/health'),
  payments: () => call<Payment[]>('/api/payments'),
  openCase: (message: string) =>
    call<{ case: Case | null; reply: string }>('/api/cases', { method: 'POST', body: JSON.stringify({ message }) }),
  getCase: (id: string) => call<Case>(`/api/cases/${id}`),
  approve: (id: string) => call<Case>(`/api/proposals/${id}/approve`, { method: 'POST' }),
  reject: (id: string) => call<Case>(`/api/proposals/${id}/reject`, { method: 'POST' }),
  skipTimer: (caseId: string) => call<Case>(`/api/demo/cases/${caseId}/skip-timer`, { method: 'POST' }),
  reset: () => call<{ ok: boolean }>('/api/demo/reset', { method: 'POST' }),
  recipient: (token: string) => call<RecipientView>(`/api/recipient/${token}`),
  recipientReturn: (token: string) => call<RecipientView>(`/api/recipient/${token}/return`, { method: 'POST' }),
}

export const isOpen = (s: CaseState) =>
  s === 'awaiting_approval' || s === 'return_requested' || s === 'awaiting_escalation_approval' || s === 'escalated'

export const timeIST = (iso: string) =>
  new Date(iso).toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', timeZone: 'Asia/Kolkata' })
