import { useEffect, useState } from 'react'
import { api, setToken, timeIST, type Case, type Health, type Notification } from './api'
import { RecipientPhone } from './Recipient'
import UserApp from './UserApp'

// Presenter view (sandbox): the user's phone, the recipient's phone, and what happens behind the scenes.

type Step = { key: string; label: string; done: boolean }

function steps(c: Case | null): Step[] {
  const has = (k: string) => !!c?.events.some((e) => e.kind === k)
  const recover = c?.proposals.find((p) => p.kind === 'recover')
  const escalate = c?.proposals.find((p) => p.kind === 'escalate')
  const documents = c?.proposals.find((p) => p.kind === 'documents')
  const closed = c?.state === 'resolved'
  return [
    { key: 'matched', label: 'Payment matched by code', done: has('payment_matched') },
    { key: 'approve', label: 'Waiting for the user’s tap', done: !!recover && recover.status !== 'pending' },
    { key: 'requested', label: 'Collect request sent, dispute filed', done: has('return_requested') },
    { key: 'timer', label: 'Durable timer: follow-up', done: has('reminder_sent') || has('request_declined') || closed },
    { key: 'escalate', label: 'Escalation waits for a tap', done: (!!escalate && escalate.status !== 'pending') || closed },
    { key: 'bank', label: 'Durable timer: recipient’s bank', done: !!documents || closed },
    { key: 'documents', label: 'Ombudsman complaint and legal notice drafted', done: has('documents_prepared') || closed },
    { key: 'closed', label: 'Money back, dispute withdrawn', done: closed },
  ]
}

export default function Demo() {
  const [ready, setReady] = useState(false)
  const [user, setUser] = useState('priya')
  const [health, setHealth] = useState<Health | null>(null)
  const [c, setC] = useState<Case | null>(null)
  const [notes, setNotes] = useState<Notification[]>([])
  const [now, setNow] = useState(Date.now())
  const [msg, setMsg] = useState('')

  async function start() {
    setReady(false)
    const s = await api.sandboxSession('priya')
    setToken(s.token)
    setUser(s.user)
    setC(null)
    setReady(true)
  }

  useEffect(() => {
    api
      .health()
      .then((h) => {
        setHealth(h)
        if (!h.sandbox) setMsg('This server is not running the sandbox (UNDO_SANDBOX=1), so the demo is unavailable.')
        else return start()
      })
      .catch(() => setMsg('API not reachable.'))
    const t = setInterval(() => setNow(Date.now()), 250)
    return () => clearInterval(t)
  }, [])

  useEffect(() => {
    if (!ready) return
    const load = () => api.notifications(user).then(setNotes).catch(() => {})
    load()
    const t = setInterval(load, 2000)
    return () => clearInterval(t)
  }, [ready, user])

  const list = steps(c)
  const current = c && c.state !== 'cancelled' ? list.findIndex((s) => !s.done) : -1
  const due = c?.next_followup_at ? Date.parse(c.next_followup_at) : null
  const secs = due ? Math.max(0, Math.ceil((due - now) / 1000)) : null
  const fmt = (s: number) => (s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m` : `${s}s`)

  return (
    <div className="stage">
      {ready ? <UserApp onCase={setC} /> : <div className="phone center muted">{msg || 'Starting the sandbox…'}</div>}

      <aside className="panel">
        <div className="panel-head">
          <h2>Behind the scenes</h2>
          {health && (
            <div className="badges">
              <span className="badge">model: {health.llm}</span>
              <span className="badge">partner: sandbox payment app</span>
              <span className="badge">v{health.version}</span>
            </div>
          )}
        </div>

        <section>
          <h3>Case workflow {c && <span className="muted">· {c.id}</span>}</h3>
          <ol className="steps">
            {list.map((s, i) => (
              <li key={s.key} className={s.done ? 'is-done' : i === current ? 'is-current' : ''}>
                <span className="dot" />
                {s.label}
                {(s.key === 'timer' || s.key === 'bank') && secs !== null && i === current && <span className="timer"> {fmt(secs)}</span>}
              </li>
            ))}
          </ol>
          <div className="controls">
            {c?.next_followup_at && (
              <button className="btn btn-quiet" onClick={() => c && api.fireFollowup(c.id).then(setC)}>
                {c.state === 'escalated' ? 'Fire bank follow-up now' : 'Fire follow-up now'}
              </button>
            )}
            <button className="btn btn-quiet" onClick={() => api.sandboxReset('priya').then(start)}>
              Reset demo
            </button>
          </div>
        </section>

        {c?.state === 'escalated' && c.escalation_ref && (
          <section>
            <h3>Recipient’s bank</h3>
            <p className="muted small">Play the bank answering escalation {c.escalation_ref}.</p>
            <div className="controls">
              <button
                className="btn btn-quiet"
                onClick={() => api.escalationAnswer(c.escalation_ref!, 'refused').then(() => api.getCase(c.id).then(setC))}
              >
                Can’t recover it
              </button>
              <button
                className="btn btn-quiet"
                onClick={() => api.escalationAnswer(c.escalation_ref!, 'reversed').then(() => api.getCase(c.id).then(setC))}
              >
                Reverse the credit
              </button>
            </div>
          </section>
        )}

        {c?.collect_request_id && (
          <section>
            <h3>Recipient’s phone</h3>
            <RecipientPhone requestId={c.collect_request_id} compact />
          </section>
        )}

        <section>
          <h3>Push notifications from the payment app</h3>
          <div className="log">
            {notes.map((n, i) => (
              <div key={i} className="log-row">
                <span className="muted">{timeIST(n.at)}</span>
                <span className="actor actor-partner">push</span>
                <span>
                  <b>{n.title}</b> {n.body}
                </span>
              </div>
            ))}
            {!notes.length && <div className="muted">None yet.</div>}
          </div>
        </section>

        <section>
          <h3>Audit log</h3>
          <p className="muted small">Append-only: the database refuses edits and deletes.</p>
          <div className="log">
            {(c?.events ?? []).map((e) => (
              <div key={e.seq} className="log-row">
                <span className="muted">{timeIST(e.ts)}</span>
                <span className={`actor actor-${e.actor}`}>{e.actor}</span>
                <span>{e.summary}</span>
              </div>
            ))}
            {!c && <div className="muted">No case yet. Send the message on the phone to start.</div>}
          </div>
        </section>
        {msg && ready && <div className="error">{msg}</div>}
      </aside>
    </div>
  )
}
