import { useEffect, useRef, useState } from 'react'
import { api, isOpen, timeIST, type Case, type Payment, type Proposal } from './api'
import Logo from './Logo'

const SUGGESTION = 'I sent ₹5,000 to the wrong number'

type Bubble = { from: 'user' | 'bot'; text: string }

// Show two numbers with the digits that differ highlighted.
function NumberDiff({
  wrong,
  right,
  positions,
  label,
}: {
  wrong: string
  right: string
  positions: number[]
  label: string
}) {
  const mark = (s: string, cls: string) =>
    s.split('').map((ch, i) => (
      <span key={i} className={positions.includes(i) ? cls : undefined}>
        {ch}
      </span>
    ))
  return (
    <div className="diff">
      <div>
        <span className="diff-label">You paid</span>
        <span className="mono">{mark(wrong, 'hl-bad')}</span>
      </div>
      <div>
        <span className="diff-label">{label}</span>
        <span className="mono">{mark(right, 'hl-good')}</span>
      </div>
    </div>
  )
}

function ProposalCard({ p, busy, onDecide }: { p: Proposal; busy: boolean; onDecide: (ok: boolean) => void }) {
  const label: Record<Proposal['status'], string> = {
    pending: 'Needs your OK',
    approved: 'Approved',
    executed: 'Done',
    rejected: 'Declined',
    withdrawn: 'No longer needed',
  }
  return (
    <div className={`proposal ${p.status}`}>
      <div className="proposal-head">
        <span className="proposal-title">{p.title}</span>
        <span className={`chip chip-${p.status}`}>{label[p.status]}</span>
      </div>
      <p className={p.kind === 'escalate' ? 'draft' : 'proposal-body'}>{p.body}</p>
      {p.status === 'pending' && (
        <div className="actions">
          <button className="btn btn-go" disabled={busy} onClick={() => onDecide(true)}>
            {p.kind === 'escalate' ? 'Approve and send' : 'Yes, go ahead'}
          </button>
          <button className="btn btn-quiet" disabled={busy} onClick={() => onDecide(false)}>
            {p.kind === 'escalate' ? 'Not now' : 'Not this one'}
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
  escalation_sent: '✉',
}

export default function UserApp({ onCase }: { onCase: (c: Case | null) => void }) {
  const [payments, setPayments] = useState<Payment[]>([])
  const [bubbles, setBubbles] = useState<Bubble[]>([])
  const [c, setC] = useState<Case | null>(null)
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const endRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    api.payments().then(setPayments).catch((e) => setError(e.message))
  }, [])

  useEffect(() => {
    onCase(c)
  }, [c, onCase])

  // Poll the open case so timers and the recipient's actions show up live.
  useEffect(() => {
    if (!c || !isOpen(c.state)) return
    const t = setInterval(() => {
      api.getCase(c.id).then(setC).catch(() => {})
    }, 1000)
    return () => clearInterval(t)
  }, [c?.id, c?.state])

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [bubbles.length, c?.events.length, c?.proposals.length])

  async function send(text: string) {
    const msg = text.trim()
    if (!msg || busy) return
    setBusy(true)
    setError('')
    setInput('')
    try {
      const out = await api.openCase(msg)
      if (out.case) {
        setBubbles([])
        setC(out.case)
      } else {
        setBubbles((b) => [...b, { from: 'user', text: msg }, { from: 'bot', text: out.reply }])
      }
    } catch (e) {
      setError((e as Error).message)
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
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const matched = c?.events.find((e) => e.kind === 'payment_matched')
  const positions = (matched?.detail.positions as number[]) ?? []
  const recover = c?.proposals.find((p) => p.kind === 'recover')
  const escalate = c?.proposals.find((p) => p.kind === 'escalate')
  const sysEvents = (c?.events ?? []).filter((e) => e.kind in EVENT_ICON)
  const returned = c?.events.find((e) => e.kind === 'money_returned')

  return (
    <div className="phone">
      <header className="phone-head">
        <Logo size={36} />
        <div>
          <div className="brand">Undo</div>
          <div className="brand-sub">Paytm · help with a payment</div>
        </div>
      </header>

      <div className="thread">
        {!c && (
          <>
            <div className="recent">
              <div className="recent-title">Recent payments</div>
              {payments.slice(0, 4).map((p) => (
                <div key={p.id} className="recent-row">
                  <span>
                    {p.to} <span className="muted">{p.number}</span>
                  </span>
                  <span>
                    {p.amount} <span className="muted">{timeIST(p.created_at)}</span>
                  </span>
                </div>
              ))}
            </div>
            <div className="bubble bot">Sent money to the wrong number? Tell me what happened and I’ll take it from there.</div>
          </>
        )}

        {bubbles.map((b, i) => (
          <div key={i} className={`bubble ${b.from}`}>
            {b.text}
          </div>
        ))}

        {c && (
          <>
            <div className="bubble user">{c.user_message}</div>
            <div className="bubble bot">
              {c.explanation}
              <NumberDiff
                wrong={c.wrong_number}
                right={c.intended_number}
                positions={positions}
                label={`${c.intended_name} (${c.intended_relation.toLowerCase()})`}
              />
            </div>
            {recover && <ProposalCard p={recover} busy={busy} onDecide={(ok) => decide(recover, ok)} />}
            {sysEvents
              .filter((e) => e.kind !== 'escalation_sent')
              .map((e) => (
                <div key={e.seq} className="event">
                  <span className="event-icon">{EVENT_ICON[e.kind]}</span>
                  <span>{e.summary}</span>
                  <span className="muted">{timeIST(e.ts)}</span>
                </div>
              ))}
            {escalate && <ProposalCard p={escalate} busy={busy} onDecide={(ok) => decide(escalate, ok)} />}
            {sysEvents
              .filter((e) => e.kind === 'escalation_sent')
              .map((e) => (
                <div key={e.seq} className="event">
                  <span className="event-icon">{EVENT_ICON[e.kind]}</span>
                  <span>{e.summary}</span>
                  <span className="muted">{timeIST(e.ts)}</span>
                </div>
              ))}
            {returned && (
              <div className="done">
                <div className="done-amount">{c.amount} is back</div>
                <div>The recipient returned it. Case {c.id} is closed and the dispute withdrawn.</div>
              </div>
            )}
            {c.state === 'cancelled' && <div className="event">Okay, I won’t do anything. The case is closed.</div>}
          </>
        )}
        {error && <div className="error">{error}</div>}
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
