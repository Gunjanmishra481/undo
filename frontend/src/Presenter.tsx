import { useEffect, useState } from 'react'
import { api, timeIST, type Case, type Health } from './api'

type Step = { key: string; label: string; done: boolean }

function steps(c: Case | null): Step[] {
  const has = (k: string) => !!c?.events.some((e) => e.kind === k)
  const recover = c?.proposals.find((p) => p.kind === 'recover')
  const escalate = c?.proposals.find((p) => p.kind === 'escalate')
  return [
    { key: 'matched', label: 'Payment matched', done: has('payment_matched') },
    { key: 'approve', label: 'Waiting for the user’s tap', done: !!recover && recover.status !== 'pending' },
    { key: 'requested', label: 'Return requested, dispute filed', done: has('return_requested') },
    { key: 'timer', label: 'Timer: follow-up', done: has('reminder_sent') || has('money_returned') },
    {
      key: 'escalate',
      label: 'Escalation waits for a tap',
      done: (!!escalate && escalate.status !== 'pending') || has('money_returned'),
    },
    { key: 'closed', label: 'Money back, case closed', done: c?.state === 'resolved' },
  ]
}

export default function Presenter({ caseNow }: { caseNow: Case | null }) {
  const [health, setHealth] = useState<Health | null>(null)
  const [now, setNow] = useState(Date.now())
  const [msg, setMsg] = useState('')

  useEffect(() => {
    api.health().then(setHealth).catch(() => setMsg('API not reachable. Is the backend running on :8000?'))
    const t = setInterval(() => setNow(Date.now()), 250)
    return () => clearInterval(t)
  }, [])

  const list = steps(caseNow)
  const current = caseNow && caseNow.state !== 'cancelled' ? list.findIndex((s) => !s.done) : -1
  const due = caseNow?.followup_due_at
  const secs = due ? Math.max(0, Math.ceil(due - now / 1000)) : null
  const token = caseNow?.recipient_url.split('/r/')[1]
  const recipientHref = token ? `${window.location.origin}/r/${token}` : null

  return (
    <aside className="panel">
      <div className="panel-head">
        <h2>Behind the scenes</h2>
        {health && (
          <div className="badges">
            <span className="badge">model: {health.llm}</span>
            <span className="badge">workflow: {health.workflow.replace('Orchestrator', '')}</span>
            <span className="badge">payments: {health.payments}</span>
          </div>
        )}
      </div>

      <section>
        <h3>Case workflow {caseNow && <span className="muted">· {caseNow.id}</span>}</h3>
        <ol className="steps">
          {list.map((s, i) => (
            <li key={s.key} className={s.done ? 'is-done' : i === current ? 'is-current' : ''}>
              <span className="dot" />
              {s.label}
              {s.key === 'timer' && secs !== null && i === current && <span className="timer"> {secs}s</span>}
            </li>
          ))}
        </ol>
        <div className="controls">
          {secs !== null && (
            <button className="btn btn-quiet" onClick={() => caseNow && api.skipTimer(caseNow.id)}>
              Skip to follow-up
            </button>
          )}
          {recipientHref && caseNow?.state !== 'awaiting_approval' && (
            <a className="btn btn-quiet" href={recipientHref} target="_blank" rel="noreferrer">
              Open recipient screen
            </a>
          )}
          <button
            className="btn btn-quiet"
            onClick={async () => {
              await api.reset()
              window.location.reload()
            }}
          >
            Reset demo
          </button>
        </div>
      </section>

      <section>
        <h3>Audit log</h3>
        <p className="muted small">Append-only: the database refuses edits and deletes.</p>
        <div className="log">
          {(caseNow?.events ?? []).map((e) => (
            <div key={e.seq} className="log-row">
              <span className="muted">{timeIST(e.ts)}</span>
              <span className={`actor actor-${e.actor}`}>{e.actor}</span>
              <span>{e.summary}</span>
            </div>
          ))}
          {!caseNow && <div className="muted">No case yet. Send the message on the phone to start.</div>}
        </div>
      </section>
      {msg && <div className="error">{msg}</div>}
    </aside>
  )
}
