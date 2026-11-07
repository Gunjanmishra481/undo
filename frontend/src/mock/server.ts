// In-browser preview server: the Undo API and the sandbox payment app, simulated inside the page.
// Used only by the phone preview build (npm run build:preview), never by the real app.
// The rules mirror the Python backend: code finds the slip, nothing runs without approval,
// and every step lands in the audit log.

import { prepare } from './documents'

type Payee = { handle: string; name: string; label: string }
type Payment = { txn_id: string; paid_at: Date; amount_paise: number; payee_handle: string; payee_name: string; note: string }
type Event = { seq: number; ts: string; actor: string; kind: string; summary: string; detail: Record<string, unknown> }
type Kind = 'recover' | 'escalate' | 'documents'
type Doc = ReturnType<typeof prepare>[number] & { id: string; created_at: string }
type Proposal = { id: string; kind: Kind; title: string; body: string; status: string; created_at: string; decided_at: string | null }
type CaseRec = {
  id: string; state: string; created_at: string; updated_at: string; user_message: string; explanation: string
  pay: Payment; payee: Payee; slip_kind: 'swap' | 'one_char'; positions: number[]
  collect_request_id: string | null; dispute_ref: string | null; escalation_ref: string | null
  reminders: number; followup_due: number | null; closed_reason: string | null
  proposals: Proposal[]; events: Event[]; documents: Doc[]
}
type Collect = { id: string; case_id: string; amount_paise: number; note: string; status: string; reminders: number }

export const FOLLOWUP_SECONDS = 45
export const BANK_WAIT_SECONDS = 30
const OPEN = ['awaiting_approval', 'return_requested', 'awaiting_escalation_approval', 'escalated',
  'awaiting_next_steps_approval', 'documents_ready']
const FRAUD = ['scam', 'fraud', 'cheat', 'otp', 'hacked', 'stolen', 'phishing', 'fake call', 'kyc', 'lottery', 'anydesk', 'unauthori']
const RECOVER = ['wrong', 'mistake', 'galti', 'incorrect', 'sent to', 'money back', 'return', 'typo', 'wrongly']

const PAYEES: Payee[] = [
  { handle: '9876544521', name: 'RAMESH KUMAR', label: 'Landlord' },
  { handle: 'amma.lakshmi@okaxis', name: 'LAKSHMI R', label: 'Amma' },
  { handle: '9123456780', name: 'SURESH M', label: 'Milk delivery' },
  { handle: 'divya.s@ptyes', name: 'DIVYA S', label: 'Divya' },
]
const TEMPLATE: [number, number, string, string, string][] = [
  [60 * 24 * 36, 5000, '9876544521', 'RAMESH KUMAR', 'Rent September'],
  [60 * 24 * 30, 840, '9123456780', 'SURESH M', 'Milk'],
  [60 * 24 * 6, 5000, '9876544521', 'RAMESH KUMAR', 'Rent October'],
  [60 * 24 * 3, 840, '9123456780', 'SURESH M', 'Milk'],
  [60 * 24 * 2, 1200, 'amma.lakshmi@okaxis', 'LAKSHMI R', ''],
  [60 * 26, 350, 'beanthere@paytm', 'BEAN THERE CAFE', 'Coffee'],
  [60 * 5, 600, 'divya.s@ptyes', 'DIVYA S', 'Movie tickets'],
  [12, 5000, '9876544512', 'KARTHIK S', 'Rent November'],
]

const hex = (n: number) => Array.from({ length: n }, () => '0123456789ABCDEF'[Math.floor(Math.random() * 16)]).join('')
const caseId = () => 'UD-' + Array.from({ length: 7 }, () => 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'[Math.floor(Math.random() * 32)]).join('')
const iso = (d = new Date()) => d.toISOString()

let payments: Payment[] = []
let cases: CaseRec[] = []
let collects: Record<string, Collect> = {}
let notes: { case_id: string; title: string; body: string; at: string }[] = []
let seq = 0
let timers: Record<string, number> = {}

function reset() {
  Object.values(timers).forEach((t) => clearTimeout(t))
  timers = {}
  const now = Date.now()
  payments = TEMPLATE.map(([mins, rs, handle, name, note]) => ({
    txn_id: 'T' + hex(12), paid_at: new Date(now - mins * 60000), amount_paise: rs * 100,
    payee_handle: handle, payee_name: name, note,
  }))
  cases = []
  collects = {}
  notes = []
}
reset()

// ---------- helpers (same rules as backend/undo/money.py, slip.py, llm.py) ----------

export function rupees(p: number) {
  return '₹' + (p / 100).toLocaleString('en-IN', { maximumFractionDigits: 2 })
}
export function mask(handle: string) {
  const at = handle.indexOf('@')
  const local = at >= 0 ? handle.slice(0, at) : handle
  const rest = at >= 0 ? handle.slice(at) : ''
  const n = local.length
  if (n <= 4) return handle
  const tail = /^\d+$/.test(local) && n >= 8 ? 4 : 2
  return local.slice(0, 2) + 'x'.repeat(n - 2 - tail) + local.slice(n - tail) + rest
}
const split = (h: string): [string, string] => {
  const [l, p = ''] = h.toLowerCase().split('@')
  return [l, p]
}
function oneEdit(a: string, b: string): ['swap' | 'one_char', number[]] | null {
  if (a.length !== b.length || a === b) return null
  const d: number[] = []
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) d.push(i)
  if (d.length === 1) return ['one_char', d]
  if (d.length === 2 && d[1] === d[0] + 1 && a[d[0]] === b[d[1]] && a[d[1]] === b[d[0]]) return ['swap', d]
  return null
}
function parseAmount(t: string): number | null {
  const m = t.match(/(?:₹|rs\.?|inr|rupees?)\s*([\d,]+(?:\.\d{1,2})?)|([\d,]+(?:\.\d{1,2})?)\s*(?:rs\.?|rupees?|\/-)/i)
  const raw = m ? m[1] || m[2] : (t.match(/\b(\d{1,3}(?:,\d{2,3})+|\d{2,7})\b/) || [])[1]
  if (!raw) return null
  const v = parseFloat(raw.replace(/,/g, ''))
  return v > 0 ? Math.round(v * 100) : null
}
const time = (d: Date) => d.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', timeZone: 'Asia/Kolkata' }).toUpperCase()
const date = (d: Date) => d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata' })
const title = (s: string) => s.toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase())

function findSlip(amount: number | null) {
  const since = Date.now() - 7 * 86400000
  const recent = payments.filter((p) => p.paid_at.getTime() >= since)
  const saved = new Set(PAYEES.map((p) => split(p.handle).join('@')))
  const count: Record<string, number> = {}
  recent.forEach((p) => (count[split(p.payee_handle).join('@')] = (count[split(p.payee_handle).join('@')] || 0) + 1))
  const hits: { pay: Payment; payee: Payee; kind: 'swap' | 'one_char'; pos: number[]; score: number }[] = []
  for (const p of recent) {
    const key = split(p.payee_handle).join('@')
    if (saved.has(key) || count[key] > 1) continue
    for (const payee of PAYEES) {
      const [lp, pp] = split(p.payee_handle)
      const [ls, ps] = split(payee.handle)
      if (pp !== ps || lp.length < 6) continue
      const hit = oneEdit(lp, ls)
      if (!hit) continue
      let score = 1
      if (amount && p.amount_paise === amount) score += 2
      if (recent.some((q) => q.payee_handle === payee.handle && q.amount_paise === p.amount_paise)) score += 1
      hits.push({ pay: p, payee, kind: hit[0], pos: hit[1], score })
    }
  }
  hits.sort((a, b) => b.score - a.score || b.pay.paid_at.getTime() - a.pay.paid_at.getTime())
  return hits[0] ?? null
}

function explanation(c: { pay: Payment; payee: Payee; kind: string; pos: number[] }) {
  const isUpi = c.payee.handle.includes('@')
  const word = isUpi ? 'UPI ID' : 'number'
  const localLen = c.payee.handle.split('@')[0].length
  const label = (c.payee.label || 'saved payee').toLowerCase()
  let why: string
  if (c.kind === 'swap') {
    let where = c.pos[c.pos.length - 1] === localLen - 1 ? 'last two characters' : 'two characters'
    if (!isUpi) where = where.replace('characters', 'digits')
    why = `The ${where} look swapped compared with your ${label}’s ${word}, ${mask(c.payee.handle)}.`
  } else {
    why = `It is one ${isUpi ? 'character' : 'digit'} off your ${label}’s ${word}, ${mask(c.payee.handle)}.`
  }
  return `Found it: ${rupees(c.pay.amount_paise)} to ${mask(c.pay.payee_handle)} (${title(c.pay.payee_name)}) at ${time(c.pay.paid_at)}. ${why} Shall I ask them to return it and raise a UPI dispute?`
}

function audit(c: CaseRec, actor: string, kind: string, summary: string, detail: Record<string, unknown> = {}) {
  c.events.push({ seq: ++seq, ts: iso(), actor, kind, summary, detail })
  c.updated_at = iso()
}
function propose(c: CaseRec, kind: Kind, t: string, body: string) {
  const p = { id: 'prp_' + hex(8).toLowerCase(), kind, title: t, body, status: 'pending', created_at: iso(), decided_at: null }
  c.proposals.push(p)
  audit(c, 'agent', 'proposed', t, { proposal_id: p.id })
}
function notify(c: CaseRec, t: string, body: string) {
  notes.push({ case_id: c.id, title: t, body, at: iso() })
}

function view(c: CaseRec) {
  return {
    id: c.id, state: c.state, created_at: c.created_at, updated_at: c.updated_at, user_message: c.user_message,
    explanation: c.explanation, amount: rupees(c.pay.amount_paise), amount_paise: c.pay.amount_paise,
    paid_at: iso(c.pay.paid_at), txn_id: c.pay.txn_id, wrong_handle: mask(c.pay.payee_handle),
    wrong_name: title(c.pay.payee_name), intended_handle: mask(c.payee.handle), intended_name: title(c.payee.name),
    intended_label: c.payee.label, slip_kind: c.slip_kind, positions: c.positions,
    collect_request_id: c.collect_request_id, dispute_ref: c.dispute_ref, escalation_ref: c.escalation_ref,
    reminders: c.reminders, next_followup_at: c.followup_due ? new Date(c.followup_due).toISOString() : null,
    closed_reason: c.closed_reason, needs_attention: false,
    proposals: c.proposals.map((p) => ({ ...p })), events: c.events.map((e) => ({ ...e })),
    documents: c.documents.map((d) => ({ ...d })),
  }
}

// ---------- the case engine ----------

function close(c: CaseRec, state: string, reason: string) {
  c.state = state
  c.closed_reason = reason
  c.followup_due = null
  clearTimeout(timers[c.id])
  c.proposals.forEach((p) => p.status === 'pending' && (p.status = 'withdrawn'))
}

function resolve(c: CaseRec) {
  audit(c, 'recipient', 'money_returned', `${rupees(c.pay.amount_paise)} returned. Case closed.`)
  close(c, 'resolved', 'money_returned')
  notify(c, 'Money back', `${rupees(c.pay.amount_paise)} has been returned to you.`)
}

function offerEscalation(c: CaseRec, why: string) {
  if (c.proposals.some((p) => p.kind === 'escalate')) return
  const body = [
    'To: Beneficiary bank, grievance desk',
    `Case: ${c.id} · ${rupees(c.pay.amount_paise)} · ${date(c.pay.paid_at)}, ${time(c.pay.paid_at)}`,
    `Credited to: ${mask(c.pay.payee_handle)} (${title(c.pay.payee_name)}), meant for ${mask(c.payee.handle)}`,
    'Recipient contacted: a request to return the money and a reminder, no reply yet',
    `UPI dispute: ${c.dispute_ref ?? 'pending'}`,
    'Asking: please contact your customer and help reverse the credit.',
  ].join('\n')
  propose(c, 'escalate', 'Escalate to the recipient’s bank', body)
  c.state = 'awaiting_escalation_approval'
  notify(c, 'Your OK is needed', `The recipient hasn’t returned ${rupees(c.pay.amount_paise)} (${why}). Approve the escalation to their bank?`)
}

function offerNextSteps(c: CaseRec, why: string) {
  c.followup_due = null
  clearTimeout(timers[c.id])
  if (c.state !== 'escalated' || c.proposals.some((p) => p.kind === 'documents')) return
  propose(c, 'documents', 'Prepare an Ombudsman complaint and a legal notice',
    'Draft a complaint to the RBI Ombudsman about your bank’s handling of the dispute, and a legal notice asking the recipient to repay under Section 72 of the Indian Contract Act. Both are filled in from this case; you review them and decide whether to send them. Nothing is sent for you.')
  c.state = 'awaiting_next_steps_approval'
  notify(c, 'Next steps ready to prepare', `${rupees(c.pay.amount_paise)} is still with the recipient (${why}). We can draft an Ombudsman complaint and a legal notice for you.`)
}

function followup(c: CaseRec) {
  c.followup_due = null
  if (c.state !== 'return_requested') return
  const cr = collects[c.collect_request_id!]
  if (cr.status === 'paid') return resolve(c)
  if (cr.status === 'pending') {
    cr.reminders++
    c.reminders++
    audit(c, 'system', 'reminder_sent', 'Reminder sent to the recipient')
  }
  offerEscalation(c, cr.status === 'pending' ? 'no reply yet' : cr.status)
}

function execute(c: CaseRec, kind: string) {
  const p = c.proposals.find((x) => x.kind === kind && x.status === 'approved')
  if (!p) throw new HttpError(409, 'Not approved')
  if (kind === 'recover') {
    const cr: Collect = { id: 'CR' + hex(10), case_id: c.id, amount_paise: c.pay.amount_paise, note: `Return of money sent by mistake (${c.id})`, status: 'pending', reminders: 0 }
    collects[cr.id] = cr
    c.collect_request_id = cr.id
    c.dispute_ref = 'UDIR' + hex(8)
    c.state = 'return_requested'
    audit(c, 'system', 'return_requested', `Request to return ${rupees(c.pay.amount_paise)} sent to ${mask(c.pay.payee_handle)}`)
    audit(c, 'system', 'dispute_filed', `UPI dispute filed: ${c.dispute_ref}`)
    c.followup_due = Date.now() + FOLLOWUP_SECONDS * 1000
    timers[c.id] = window.setTimeout(() => followup(c), FOLLOWUP_SECONDS * 1000)
  } else if (kind === 'escalate') {
    c.escalation_ref = 'ESC' + hex(8)
    c.state = 'escalated'
    audit(c, 'system', 'escalation_sent', `Escalation sent to the recipient’s bank: ${c.escalation_ref}`)
    c.followup_due = Date.now() + BANK_WAIT_SECONDS * 1000
    timers[c.id] = window.setTimeout(() => offerNextSteps(c, 'no reply from the recipient’s bank'), BANK_WAIT_SECONDS * 1000)
  } else if (kind === 'documents') {
    const facts = {
      id: c.id, txn_id: c.pay.txn_id, amount: rupees(c.pay.amount_paise), paid_at: c.pay.paid_at, handle: c.pay.payee_handle,
      name: title(c.pay.payee_name), intended: title(c.payee.name), dispute_ref: c.dispute_ref, escalation_ref: c.escalation_ref,
    }
    c.documents = prepare(facts, c.events, new Date()).map((d) => ({ ...d, id: 'doc_' + hex(8).toLowerCase(), created_at: iso() }))
    c.state = 'documents_ready'
    audit(c, 'system', 'documents_prepared', 'Drafted an RBI Ombudsman complaint and a legal notice for you to review')
    notify(c, 'Your drafts are ready', 'Review, fill in your details and send them when you’re ready.')
  }
  p.status = 'executed'
}

// ---------- routes ----------

class HttpError extends Error {
  status: number
  constructor(status: number, msg: string) {
    super(msg)
    this.status = status
  }
}

function getCase(id: string) {
  const c = cases.find((x) => x.id === id)
  if (!c) throw new HttpError(404, 'Not found')
  return c
}

function route(method: string, path: string, body: Record<string, unknown>): unknown {
  let m: RegExpMatchArray | null
  if (path === '/api/health') return { ok: true, version: '1.0.0', llm: 'offline', sandbox: true, preview: true }
  if (method === 'POST' && path === '/sandbox/session') {
    if (body.reset !== false) reset()
    return { token: 'preview', user: 'priya', partner: 'Sandbox payment app' }
  }
  if (method === 'POST' && path === '/sandbox/reset') {
    reset()
    return { ok: true }
  }
  if (path === '/v1/me/payments') {
    const labels = Object.fromEntries(PAYEES.map((p) => [p.handle, p.label || title(p.name)]))
    return [...payments].sort((a, b) => b.paid_at.getTime() - a.paid_at.getTime()).slice(0, 10).map((p) => ({
      txn_id: p.txn_id, paid_at: iso(p.paid_at), amount: rupees(p.amount_paise),
      to: labels[p.payee_handle] ?? title(p.payee_name), handle: mask(p.payee_handle), note: p.note,
    }))
  }
  if (method === 'GET' && path === '/v1/me/cases') {
    return [...cases].reverse().map((c) => ({ id: c.id, state: c.state, amount: rupees(c.pay.amount_paise), created_at: c.created_at, wrong_handle: mask(c.pay.payee_handle) }))
  }
  if (method === 'POST' && path === '/v1/me/cases') {
    const msg = String(body.message ?? '')
    const low = msg.toLowerCase()
    if (FRAUD.some((w) => low.includes(w))) {
      return { case: null, outcome: 'fraud', reply: 'This sounds like fraud rather than a typo, so I’m handing it to a person on the support team now. Please also call the national cyber-fraud helpline 1930 or report at cybercrime.gov.in, as quickly as you can: the first hours matter most. Never share an OTP or PIN with anyone.' }
    }
    const amount = parseAmount(msg)
    if (!RECOVER.some((w) => low.includes(w)) && !amount) {
      return { case: null, outcome: 'off_topic', reply: 'I help get back money sent to the wrong number or UPI ID. Tell me what happened, for example: “I sent ₹500 to the wrong number.”' }
    }
    const slip = findSlip(amount)
    if (!slip) return { case: null, outcome: 'not_found', reply: 'I couldn’t find a recent payment that looks like a slip. Which payment was it? You can pick it from your history.' }
    const existing = cases.find((c) => c.pay.txn_id === slip.pay.txn_id && OPEN.includes(c.state))
    if (existing) return { case: view(existing), outcome: 'existing', reply: 'You already have an open case for this payment.' }
    const c: CaseRec = {
      id: caseId(), state: 'awaiting_approval', created_at: iso(), updated_at: iso(), user_message: msg,
      explanation: explanation(slip), pay: slip.pay, payee: slip.payee, slip_kind: slip.kind, positions: slip.pos,
      collect_request_id: null, dispute_ref: null, escalation_ref: null, reminders: 0, followup_due: null,
      closed_reason: null, proposals: [], events: [], documents: [],
    }
    cases.push(c)
    audit(c, 'user', 'case_opened', 'Asked for help', { message: msg })
    audit(c, 'agent', 'payment_matched', `Matched ${rupees(c.pay.amount_paise)} to ${mask(c.pay.payee_handle)} at ${time(c.pay.paid_at)}`)
    propose(c, 'recover', 'Ask for the money back and raise a UPI dispute',
      `Send ${title(c.pay.payee_name)} a UPI request to return ${rupees(c.pay.amount_paise)}, with a reminder if needed, and file a UPI dispute with the payment as evidence.`)
    return { case: view(c), outcome: 'slip', reply: c.explanation }
  }
  if ((m = path.match(/^\/v1\/me\/cases\/([\w-]+)$/))) return view(getCase(m[1]))
  if (method === 'POST' && (m = path.match(/^\/v1\/me\/proposals\/([\w-]+)\/(approve|reject)$/))) {
    const c = cases.find((x) => x.proposals.some((p) => p.id === m![1]))
    if (!c) throw new HttpError(404, 'Not found')
    if (!OPEN.includes(c.state)) throw new HttpError(409, `Case is ${c.state}`)
    const p = c.proposals.find((x) => x.id === m![1])!
    if (p.status !== 'pending') throw new HttpError(409, `Proposal is already ${p.status}`)
    p.decided_at = iso()
    if (m[2] === 'approve') {
      p.status = 'approved'
      audit(c, 'user', 'approved', `Approved: ${p.title}`, { proposal_id: p.id })
      execute(c, p.kind)
    } else {
      p.status = 'rejected'
      audit(c, 'user', 'rejected', `Declined: ${p.title}`)
      if (p.kind === 'recover') close(c, 'cancelled', 'user_declined')
      else if (p.kind === 'documents') c.state = 'escalated'
      else c.state = 'return_requested'
    }
    return view(c)
  }
  if ((m = path.match(/^\/sandbox\/recipient\/([\w-]+)$/))) {
    const cr = collects[m[1]]
    if (!cr) throw new HttpError(404, 'Not found')
    return { request_id: cr.id, amount_paise: cr.amount_paise, note: cr.note, status: cr.status, reminders: cr.reminders }
  }
  if (method === 'POST' && (m = path.match(/^\/sandbox\/recipient\/([\w-]+)\/(pay|decline)$/))) {
    const cr = collects[m[1]]
    if (!cr) throw new HttpError(404, 'Not found')
    if (cr.status === 'pending') {
      cr.status = m[2] === 'pay' ? 'paid' : 'declined'
      const c = getCase(cr.case_id)
      if (OPEN.includes(c.state)) {
        if (cr.status === 'paid') resolve(c)
        else {
          audit(c, 'recipient', 'request_declined', 'The recipient’s request was declined')
          if (c.state === 'return_requested') {
            clearTimeout(timers[c.id])
            c.followup_due = null
            offerEscalation(c, 'declined')
          }
        }
      }
    }
    return { request_id: cr.id, amount_paise: cr.amount_paise, note: cr.note, status: cr.status, reminders: cr.reminders }
  }
  if (method === 'POST' && (m = path.match(/^\/sandbox\/cases\/([\w-]+)\/fire-followup$/))) {
    const c = getCase(m[1])
    if (!c.followup_due) throw new HttpError(409, 'No follow-up is waiting for this case')
    clearTimeout(timers[c.id])
    if (c.state === 'escalated') offerNextSteps(c, 'no reply from the recipient’s bank')
    else followup(c)
    return view(c)
  }
  if (method === 'POST' && (m = path.match(/^\/sandbox\/escalations\/(\w+)\/(refused|reversed)$/))) {
    const c = cases.find((x) => x.escalation_ref === m![1])
    if (!c) throw new HttpError(404, 'Not found')
    if (OPEN.includes(c.state)) {
      if (m[2] === 'reversed') {
        audit(c, 'partner', 'money_returned', `${rupees(c.pay.amount_paise)} returned by the recipient’s bank. Case closed.`)
        close(c, 'resolved', 'money_returned')
        notify(c, 'Money back', `${rupees(c.pay.amount_paise)} has been returned to you.`)
      } else if (!c.events.some((e) => e.kind === 'escalation_refused')) {
        audit(c, 'partner', 'escalation_refused', 'The recipient’s bank couldn’t recover the money')
        offerNextSteps(c, 'the recipient’s bank couldn’t recover it')
      }
    }
    return { escalation_ref: c.escalation_ref }
  }
  if ((m = path.match(/^\/sandbox\/notifications\/(\w+)$/))) return notes
  throw new HttpError(404, 'Not found')
}

// Route the app's API calls to this simulation instead of the network.
export function installPreviewServer() {
  ;(globalThis as { undoPreview?: boolean }).undoPreview = true
  const realFetch = window.fetch.bind(window)
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, window.location.href)
    if (!/^\/(api|v1|sandbox)\//.test(url.pathname)) return realFetch(input, init)
    const method = (init?.method ?? 'GET').toUpperCase()
    let body: Record<string, unknown> = {}
    try {
      body = init?.body ? JSON.parse(String(init.body)) : {}
    } catch {
      body = {}
    }
    await new Promise((r) => setTimeout(r, 120)) // feel like a network
    try {
      const data = route(method, url.pathname, body)
      return new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } })
    } catch (e) {
      const status = e instanceof HttpError ? e.status : 500
      return new Response(JSON.stringify({ detail: (e as Error).message }), { status, headers: { 'Content-Type': 'application/json' } })
    }
  }
}
