import { useCallback, useEffect, useRef, useState } from 'react'
import {
  api,
  ApiError,
  isOpen,
  isPreview,
  timeIST,
  type Case,
  type CaseDocument,
  type CaseSummary,
  type OpenResult,
  type Payment,
  type Proposal,
} from './api'
import Logo from './Logo'

const SUGGESTION = 'I sent ₹5,000 to the wrong number'

type Bubble = { from: 'user' | 'bot'; text: string; tone?: 'warn' }

// Two handles with the characters that differ highlighted.
function HandleDiff({ c }: { c: Case }) {
  const mark = (s: string, cls: string) =>
    s.split('').map((ch, i) => (
      <span key={i} className={c.positions.includes(i) ? cls : undefined}>
        {ch}
      </span>
    ))
  return (
    <div className="diff">
      <div>
        <span className="diff-label">You paid</span>
        <span className="mono">{mark(c.wrong_handle, 'hl-bad')}</span>
      </div>
      <div>
        <span className="diff-label">
          {c.intended_name}
          {c.intended_label ? ` (${c.intended_label.toLowerCase()})` : ''}
        </span>
        <span className="mono">{mark(c.intended_handle, 'hl-good')}</span>
      </div>
    </div>
  )
}

const STATUS_LABEL: Record<Proposal['status'], string> = {
  pending: 'Needs your OK',
  approved: 'Working on it',
  executed: 'Done',
  rejected: 'Declined',
  withdrawn: 'No longer needed',
}

const LABELS: Record<Proposal['kind'], [string, string]> = {
  recover: ['Yes, go ahead', 'Not this one'],
  escalate: ['Approve and send', 'Not now'],
  documents: ['Prepare them', 'Not now'],
}

function DocumentCard({ caseId, d }: { caseId: string; d: CaseDocument }) {
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState('')
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(d.body)
      setNote('Copied')
    } catch {
      setOpen(true)
      setNote('Select the text below to copy it')
    }
  }
  const download = async () => {
    try {
      const url = URL.createObjectURL(await api.documentBlob(caseId, d.id))
      const a = Object.assign(document.createElement('a'), { href: url, download: d.filename })
      a.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (e) {
      setNote(e instanceof Error ? e.message : 'Download failed')
    }
  }
  const hint =
    d.kind === 'ombudsman_complaint'
      ? 'File it yourself at cms.rbi.org.in. Not through a lawyer.'
      : 'Have a lawyer review it, then send it by registered post.'
  return (
    <div className="doc">
      <div className="doc-head">
        <span className="doc-icon" aria-hidden>
          {d.kind === 'ombudsman_complaint' ? '⚖' : '✎'}
        </span>
        <div>
          <div className="proposal-title">{d.title}</div>
          <div className="muted doc-hint">{hint}</div>
        </div>
      </div>
      {open && <pre className="draft doc-body">{d.body}</pre>}
      <div className="actions">
        <button className="btn btn-quiet" onClick={() => setOpen(!open)}>
          {open ? 'Hide' : 'Read'}
        </button>
        <button className="btn btn-quiet" onClick={copy}>
          Copy
        </button>
        {!isPreview() && (
          <button className="btn btn-quiet" onClick={download}>
            Download
          </button>
        )}
        {note && <span className="muted doc-note">{note}</span>}
      </div>
    </div>
  )
}

function ProposalCard({ p, busy, onDecide }: { p: Proposal; busy: boolean; onDecide: (ok: boolean) => void }) {
  return (
    <div className={`proposal ${p.status}`}>
      <div className="proposal-head">
        <span className="proposal-title">{p.title}</span>
        <span className={`chip chip-${p.status}`}>{STATUS_LABEL[p.status]}</span>
      </div>
      <p className={p.kind === 'escalate' ? 'draft' : 'proposal-body'}>{p.body}</p>
      {p.status === 'pending' && (
        <div className="actions">
          <button className="btn btn-go" disabled={busy} onClick={() => onDecide(true)}>
            {LABELS[p.kind][0]}
          </button>
          <button className="btn btn-quiet" disabled={busy} onClick={() => onDecide(false)}>
            {LABELS[p.kind][1]}
          </button>
        </div>
      )}
    </div>
  )
}

const EVENT_ICON: Record<string, string> = {
  return_requested: '↩',
  dispute_filed: '§',
  reminder_sent: '⏰',
  request_declined: '✕',
  request_expired: '⌛',
  escalation_sent: '✉',
  action_delayed: '…',
  action_failed: '!',
  dispute_updated: '§',
  dispute_rejected: '✕',
  escalation_refused: '✕',
  escalation_updated: '✉',
  documents_prepared: '⚖',
}

const STATE_LINE: Partial<Record<Case['state'], string>> = {
  return_requested: 'Waiting for the recipient to return it. I’ll remind them if needed.',
  escalated: 'Escalated to the recipient’s bank. I’ll tell you as soon as anything changes.',
  documents_ready:
    'Fill in the [bracketed] details, then send them when you’re ready. Undo doesn’t send them for you. If the money comes back, I’ll close the case.',
}

export default function UserApp({
  onCase,
  onSessionExpired,
}: {
  onCase?: (c: Case | null) => void
  onSessionExpired?: () => void
}) {
  const [payments, setPayments] = useState<Payment[]>([])
  const [history, setHistory] = useState<CaseSummary[]>([])
  const [bubbles, setBubbles] = useState<Bubble[]>([])
  const [c, setC] = useState<Case | null>(null)
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const endRef = useRef<HTMLDivElement>(null)

  const fail = useCallback(
    (e: unknown) => {
      if (e instanceof ApiError && e.status === 401) onSessionExpired?.()
      else setError((e as Error).message)
    },
    [onSessionExpired],
  )

  useEffect(() => {
    api.payments().then(setPayments).catch(fail)
    api
      .cases()
      .then((list) => {
        setHistory(list)
        const open = list.find((x) => isOpen(x.state))
        if (open) api.getCase(open.id).then(setC).catch(fail)
      })
      .catch(fail)
  }, [fail])

  useEffect(() => onCase?.(c), [c, onCase])

  // Poll the open case so timers and the recipient's actions show up live.
  useEffect(() => {
    if (!c || !isOpen(c.state)) return
    const t = setInterval(() => {
      api.getCase(c.id).then(setC).catch(() => {})
    }, 2000)
    return () => clearInterval(t)
  }, [c?.id, c?.state])

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [bubbles.length, c?.events.length, c?.proposals.length, c?.state])

  async function send(text: string) {
    const msg = text.trim()
    if (!msg || busy) return
    setBusy(true)
    setError('')
    setInput('')
    try {
      const out: OpenResult = await api.openCase(msg)
      if (out.case) {
        setBubbles([])
        setC(out.case)
      } else {
        setBubbles((b) => [
          ...b,
          { from: 'user', text: msg },
          { from: 'bot', text: out.reply, tone: out.outcome === 'fraud' ? 'warn' : undefined },
        ])
      }
    } catch (e) {
      fail(e)
    } finally {
      setBusy(false)
    }
  }

  async function decide(p: Proposal, ok: boolean) {
    setBusy(true)
    setError('')
    try {
      setC(await (ok ? api.approve(p.id) : api.reject(p.id)))
    } catch (e) {
      fail(e)
    } finally {
      setBusy(false)
    }
  }

  async function openPast(id: string) {
    try {
      setBubbles([])
      setC(await api.getCase(id))
    } catch (e) {
      fail(e)
    }
  }

  const sysEvents = (c?.events ?? []).filter((e) => e.kind in EVENT_ICON)
  // Proposals and events in the order they happened: a proposal sits where it was made.
  const proposedAt = (p: Proposal) =>
    c?.events.find((e) => e.kind === 'proposed' && e.detail.proposal_id === p.id)?.seq ?? 0
  const timeline = [
    ...(c?.proposals ?? []).map((p) => ({ seq: proposedAt(p), p, e: undefined })),
    ...sysEvents.map((e) => ({ seq: e.seq, p: undefined, e })),
  ].sort((a, b) => a.seq - b.seq)
  const returned = c?.state === 'resolved'

  const EventRow = ({ e }: { e: (typeof sysEvents)[number] }) => (
    <div className={`event ${e.kind === 'action_failed' ? 'event-bad' : ''}`}>
      <span className="event-icon">{EVENT_ICON[e.kind]}</span>
      <span>{e.summary}</span>
      <span className="muted">{timeIST(e.ts)}</span>
    </div>
  )

  return (
    <div className="phone">
      <header className="phone-head">
        <Logo size={36} />
        <div>
          <div className="brand">Undo</div>
          <div className="brand-sub">Get back money sent by mistake</div>
        </div>
        {c && !isOpen(c.state) && (
          <button
            className="btn btn-quiet head-btn"
            onClick={() => {
              setC(null)
              api.cases().then(setHistory).catch(() => {})
            }}
          >
            New
          </button>
        )}
      </header>

      <div className="thread" aria-live="polite">
        {!c && (
          <>
            <div className="recent">
              <div className="recent-title">Recent payments</div>
              {payments.slice(0, 4).map((p) => (
                <div key={p.txn_id} className="recent-row">
                  <span>
                    {p.to} <span className="muted">{p.handle}</span>
                  </span>
                  <span>
                    {p.amount} <span className="muted">{timeIST(p.paid_at)}</span>
                  </span>
                </div>
              ))}
              {!payments.length && <div className="muted">Loading…</div>}
            </div>
            {history.length > 0 && (
              <div className="recent">
                <div className="recent-title">Your cases</div>
                {history.slice(0, 3).map((h) => (
                  <button key={h.id} className="recent-row linklike" onClick={() => openPast(h.id)}>
                    <span>
                      {h.id} <span className="muted">{h.wrong_handle}</span>
                    </span>
                    <span>
                      {h.amount} <span className={`muted state-${h.state}`}>{h.state.replace(/_/g, ' ')}</span>
                    </span>
                  </button>
                ))}
              </div>
            )}
            <div className="bubble bot">
              Sent money to the wrong number or UPI ID? Tell me what happened and I’ll take it from there.
            </div>
          </>
        )}

        {bubbles.map((b, i) => (
          <div key={i} className={`bubble ${b.from} ${b.tone === 'warn' ? 'warn' : ''}`}>
            {b.text}
          </div>
        ))}

        {c && (
          <>
            <div className="bubble user">{c.user_message}</div>
            <div className="bubble bot">
              {c.explanation}
              <HandleDiff c={c} />
            </div>
            {timeline.map(({ p, e }) =>
              p ? (
                <ProposalCard key={p.id} p={p} busy={busy} onDecide={(ok) => decide(p, ok)} />
              ) : (
                <EventRow key={e!.seq} e={e!} />
              ),
            )}
            {c.documents?.map((d) => (
              <DocumentCard key={d.id} caseId={c.id} d={d} />
            ))}
            {STATE_LINE[c.state] && <div className="status-line">{STATE_LINE[c.state]}</div>}
            {returned && (
              <div className="done">
                <div className="done-amount">{c.amount} is back</div>
                <div>The recipient returned it. Case {c.id} is closed and the dispute withdrawn.</div>
              </div>
            )}
            {c.state === 'cancelled' && <div className="event">Okay, I won’t do anything. The case is closed.</div>}
          </>
        )}
        {error && (
          <div className="error" role="alert">
            {error}
          </div>
        )}
        <div ref={endRef} />
      </div>

      {(!c || !isOpen(c.state)) && (
        <footer className="composer">
          {!input && !c && (
            <button className="suggest" onClick={() => send(SUGGESTION)} disabled={busy}>
              {SUGGESTION}
            </button>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault()
              send(input)
            }}
          >
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Describe what happened"
              aria-label="Describe what happened"
              maxLength={500}
            />
            <button className="btn btn-go" disabled={busy || !input.trim()}>
              Send
            </button>
          </form>
        </footer>
      )}
    </div>
  )
}
