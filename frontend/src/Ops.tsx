import { useCallback, useEffect, useState } from 'react'
import {
  api,
  ApiError,
  initOpsToken,
  opsApi,
  setOpsToken,
  timeIST,
  dateIST,
  type FraudReport,
  type OpsCase,
  type OpsCaseRow,
  type OpsHook,
  type OpsSummary,
} from './api'
import Logo from './Logo'

// Ops console for the partner's support staff. Staff can read, add notes, retry and close.
// They can never approve a money action for a user.

type Tab = 'queue' | 'fraud' | 'webhooks'
type Me = { staff: string; role: 'agent' | 'admin'; partner: string }

const FILTERS: { key: string; label: string; state?: string; attention?: boolean }[] = [
  { key: 'open', label: 'Open', state: 'open' },
  { key: 'attention', label: 'Needs attention', attention: true },
  { key: 'resolved', label: 'Resolved', state: 'resolved' },
  { key: 'cancelled', label: 'Cancelled', state: 'cancelled' },
  { key: 'all', label: 'All' },
]

const stateLabel = (s: string) => s.replace(/_/g, ' ')

function SignIn({ onToken }: { onToken: (t: string) => void }) {
  const [sandbox, setSandbox] = useState(false)
  useEffect(() => {
    api.health().then((h) => setSandbox(h.sandbox)).catch(() => {})
  }, [])
  return (
    <div className="solo">
      <div className="phone center">
        <Logo size={56} />
        <h2 className="ops-title">Undo ops console</h2>
        <p className="muted">Open the console from your company’s support portal.</p>
        {sandbox && (
          <div className="actions">
            <button className="btn btn-go" onClick={() => opsApi.sandboxSession('admin').then((r) => onToken(r.token))}>
              Sign in as admin (sandbox)
            </button>
            <button className="btn btn-quiet" onClick={() => opsApi.sandboxSession('agent').then((r) => onToken(r.token))}>
              Sign in as agent
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

function Tiles({ s }: { s: OpsSummary | null }) {
  if (!s) return null
  const tiles = [
    { label: 'Open cases', value: String(s.open) },
    { label: 'Need attention', value: String(s.needs_attention), alert: s.needs_attention > 0 },
    { label: 'Fraud reports open', value: String(s.fraud_open), alert: s.fraud_open > 0 },
    { label: 'Recovered', value: s.recovered },
    { label: 'Recovery rate', value: s.recovery_rate === null ? 'none yet' : `${Math.round(s.recovery_rate * 100)}%` },
    { label: 'Oldest open', value: s.oldest_open_hours === null ? 'none' : `${s.oldest_open_hours} h` },
  ]
  return (
    <div className="tiles">
      {tiles.map((t) => (
        <div key={t.label} className={`tile ${t.alert ? 'tile-alert' : ''}`}>
          <div className="tile-value">{t.value}</div>
          <div className="tile-label">{t.label}</div>
        </div>
      ))}
    </div>
  )
}

function CaseDetail({ id, me, onChanged }: { id: string; me: Me; onChanged: () => void }) {
  const [c, setC] = useState<OpsCase | null>(null)
  const [note, setNote] = useState('')
  const [closeNote, setCloseNote] = useState('')
  const [outcome, setOutcome] = useState('resolved_offline')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    setC(null)
    opsApi.case(id).then(setC).catch((e) => setErr(e.message))
  }, [id])

  async function run(fn: () => Promise<OpsCase>) {
    setBusy(true)
    setErr('')
    try {
      setC(await fn())
      onChanged()
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (!c) return <div className="detail muted">{err || 'Loading…'}</div>
  const open = !['resolved', 'cancelled'].includes(c.state)
  const failed = c.timers.some((t) => t.status === 'failed')

  return (
    <div className="detail">
      <div className="detail-head">
        <div>
          <h3>
            {c.id} {c.needs_attention && <span className="chip chip-rejected">needs attention</span>}
          </h3>
          <div className="muted small">
            User {c.user_id} · opened {dateIST(c.created_at)}, {timeIST(c.created_at)}
          </div>
        </div>
        <span className={`chip state-chip state-${c.state}`}>{stateLabel(c.state)}</span>
      </div>

      <dl className="facts">
        <dt>Amount</dt>
        <dd>{c.amount}</dd>
        <dt>Paid to</dt>
        <dd className="mono">
          {c.wrong_handle} ({c.wrong_name})
        </dd>
        <dt>Meant for</dt>
        <dd className="mono">
          {c.intended_handle} ({c.intended_name}
          {c.intended_label ? `, ${c.intended_label}` : ''})
        </dd>
        <dt>Transaction</dt>
        <dd className="mono">{c.txn_id}</dd>
        <dt>Collect request</dt>
        <dd className="mono">{c.collect_request_id ?? 'not sent'}</dd>
        <dt>Dispute</dt>
        <dd className="mono">{c.dispute_ref ?? 'not filed'}</dd>
        <dt>Escalation</dt>
        <dd className="mono">{c.escalation_ref ?? 'none'}</dd>
      </dl>

      {open && (
        <div className="ops-actions">
          {failed && (
            <button className="btn btn-go" disabled={busy} onClick={() => run(() => opsApi.retry(c.id))}>
              Retry failed action
            </button>
          )}
          {me.role === 'admin' && (
            <form
              className="close-form"
              onSubmit={(e) => {
                e.preventDefault()
                run(() => opsApi.close(c.id, outcome, closeNote)).then(() => setCloseNote(''))
              }}
            >
              <select value={outcome} onChange={(e) => setOutcome(e.target.value)} aria-label="Outcome">
                <option value="resolved_offline">Resolved outside Undo</option>
                <option value="closed_by_support">Close without recovery</option>
              </select>
              <input
                value={closeNote}
                onChange={(e) => setCloseNote(e.target.value)}
                placeholder="Reason (required)"
                aria-label="Reason for closing"
              />
              <button className="btn btn-quiet" disabled={busy || closeNote.trim().length < 3}>
                Close case
              </button>
            </form>
          )}
          <p className="muted small">Only the user can approve actions that move money.</p>
        </div>
      )}

      <h4>Timeline</h4>
      <div className="log">
        {c.events.map((e) => (
          <div key={e.seq} className="log-row">
            <span className="muted">{timeIST(e.ts)}</span>
            <span className={`actor actor-${e.actor}`}>{e.actor}</span>
            <span>
              {e.summary}
              {e.kind === 'note' && <span className="muted"> · {String(e.detail.staff ?? '')}</span>}
            </span>
          </div>
        ))}
      </div>
      <form
        className="note-form"
        onSubmit={(e) => {
          e.preventDefault()
          run(() => opsApi.note(c.id, note)).then(() => setNote(''))
        }}
      >
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Add an internal note" aria-label="Internal note" />
        <button className="btn btn-quiet" disabled={busy || !note.trim()}>
          Add note
        </button>
      </form>

      <h4>Actions and timers</h4>
      <table className="ops-table compact">
        <thead>
          <tr>
            <th>Kind</th>
            <th>Status</th>
            <th>Due</th>
            <th>Tries</th>
          </tr>
        </thead>
        <tbody>
          {c.timers.map((t) => (
            <tr key={t.id} title={t.last_error ?? ''}>
              <td>{t.kind}</td>
              <td className={`st-${t.status}`}>{t.status}</td>
              <td>{timeIST(t.due_at)}</td>
              <td>{t.attempts}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {c.documents?.length > 0 && (
        <>
          <h4>Drafts prepared for the user</h4>
          {c.documents.map((d) => (
            <details key={d.id} className="ops-doc">
              <summary>
                {d.title} <span className="muted">· {timeIST(d.created_at)}</span>
              </summary>
              <pre className="draft">{d.body}</pre>
            </details>
          ))}
        </>
      )}

      <h4>Webhooks to your systems</h4>
      <table className="ops-table compact">
        <tbody>
          {c.webhooks.map((w) => (
            <tr key={w.id} title={w.last_error ?? ''}>
              <td>{w.type}</td>
              <td className={`st-${w.status}`}>{w.status}</td>
              <td>{timeIST(w.created_at)}</td>
            </tr>
          ))}
          {!c.webhooks.length && (
            <tr>
              <td className="muted">None</td>
            </tr>
          )}
        </tbody>
      </table>
      {err && <div className="error">{err}</div>}
    </div>
  )
}

function Queue({ me, onChanged }: { me: Me; onChanged: () => void }) {
  const [filter, setFilter] = useState('open')
  const [q, setQ] = useState('')
  const [rows, setRows] = useState<OpsCaseRow[]>([])
  const [total, setTotal] = useState(0)
  const [sel, setSel] = useState<string | null>(null)

  const load = useCallback(() => {
    const f = FILTERS.find((x) => x.key === filter)!
    opsApi
      .cases({ state: f.state, attention: f.attention, q: q.trim() || undefined })
      .then((r) => {
        setRows(r.cases)
        setTotal(r.total)
      })
      .catch(() => {})
  }, [filter, q])

  useEffect(() => {
    load()
    const t = setInterval(load, 5000)
    return () => clearInterval(t)
  }, [load])

  return (
    <div className="queue">
      <div className="queue-list">
        <div className="filters">
          {FILTERS.map((f) => (
            <button key={f.key} className={`pill ${filter === f.key ? 'pill-on' : ''}`} onClick={() => setFilter(f.key)}>
              {f.label}
            </button>
          ))}
          <input className="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Case, transaction, dispute or user ID" aria-label="Search" />
        </div>
        <table className="ops-table">
          <thead>
            <tr>
              <th>Case</th>
              <th>State</th>
              <th>User</th>
              <th>Amount</th>
              <th>Age</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className={`${sel === r.id ? 'sel' : ''} ${r.needs_attention ? 'attn' : ''}`} onClick={() => setSel(r.id)}>
                <td className="mono">{r.id}</td>
                <td>{stateLabel(r.state)}</td>
                <td>{r.user_id}</td>
                <td>{r.amount}</td>
                <td>{r.age_hours < 1 ? `${Math.round(r.age_hours * 60)} min` : `${r.age_hours} h`}</td>
              </tr>
            ))}
            {!rows.length && (
              <tr>
                <td colSpan={5} className="muted">
                  No cases here.
                </td>
              </tr>
            )}
          </tbody>
        </table>
        <div className="muted small">{total} total</div>
      </div>
      {sel ? (
        <CaseDetail
          id={sel}
          me={me}
          onChanged={() => {
            load()
            onChanged()
          }}
        />
      ) : (
        <div className="detail muted">Pick a case to see its timeline.</div>
      )}
    </div>
  )
}

function Fraud({ onChanged }: { onChanged: () => void }) {
  const [rows, setRows] = useState<FraudReport[]>([])
  const load = useCallback(() => opsApi.fraud().then(setRows).catch(() => {}), [])
  useEffect(() => {
    load()
  }, [load])
  const set = async (id: string, status: string) => {
    const resolution = status === 'closed' ? window.prompt('Resolution (what was done)?') ?? undefined : undefined
    await opsApi.updateFraud(id, status, resolution)
    load()
    onChanged()
  }
  return (
    <table className="ops-table">
      <thead>
        <tr>
          <th>Reported</th>
          <th>User</th>
          <th>What they said</th>
          <th>Status</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.id} className={r.status === 'open' ? 'attn' : ''}>
            <td>
              {dateIST(r.created_at)}, {timeIST(r.created_at)}
            </td>
            <td>{r.user_id}</td>
            <td>{r.message}</td>
            <td>
              {r.status}
              {r.assigned_to && <div className="muted small">{r.assigned_to}</div>}
              {r.resolution && <div className="muted small">{r.resolution}</div>}
            </td>
            <td className="nowrap">
              {r.status === 'open' && (
                <button className="btn btn-quiet" onClick={() => set(r.id, 'in_review')}>
                  Take it
                </button>
              )}
              {r.status !== 'closed' && (
                <button className="btn btn-quiet" onClick={() => set(r.id, 'closed')}>
                  Close
                </button>
              )}
            </td>
          </tr>
        ))}
        {!rows.length && (
          <tr>
            <td colSpan={5} className="muted">
              No fraud reports.
            </td>
          </tr>
        )}
      </tbody>
    </table>
  )
}

function Webhooks({ onChanged }: { onChanged: () => void }) {
  const [rows, setRows] = useState<OpsHook[]>([])
  const [status, setStatus] = useState('failed')
  const load = useCallback(() => opsApi.webhooks(status || undefined).then(setRows).catch(() => {}), [status])
  useEffect(() => {
    load()
  }, [load])
  return (
    <div>
      <div className="filters">
        {['failed', 'pending', 'delivered', ''].map((s) => (
          <button key={s || 'all'} className={`pill ${status === s ? 'pill-on' : ''}`} onClick={() => setStatus(s)}>
            {s || 'all'}
          </button>
        ))}
      </div>
      <table className="ops-table">
        <thead>
          <tr>
            <th>Event</th>
            <th>Case</th>
            <th>Status</th>
            <th>Tries</th>
            <th>Last error</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {rows.map((w) => (
            <tr key={w.id}>
              <td>{w.type}</td>
              <td className="mono">{w.case_id ?? 'none'}</td>
              <td className={`st-${w.status}`}>{w.status}</td>
              <td>{w.attempts}</td>
              <td className="muted small">{w.last_error ?? ''}</td>
              <td>
                {w.status !== 'delivered' && (
                  <button
                    className="btn btn-quiet"
                    onClick={async () => {
                      await opsApi.redeliver(w.id)
                      load()
                      onChanged()
                    }}
                  >
                    Redeliver
                  </button>
                )}
              </td>
            </tr>
          ))}
          {!rows.length && (
            <tr>
              <td colSpan={6} className="muted">
                Nothing here.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}

export default function Ops() {
  const [token, setTok] = useState<string | null>(() => initOpsToken())
  const [me, setMe] = useState<Me | null>(null)
  const [tab, setTab] = useState<Tab>('queue')
  const [summary, setSummary] = useState<OpsSummary | null>(null)

  const refresh = useCallback(() => {
    opsApi.summary().then(setSummary).catch(() => {})
  }, [])

  useEffect(() => {
    if (!token) return
    opsApi
      .me()
      .then(setMe)
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) {
          setOpsToken(null)
          setTok(null)
        }
      })
    refresh()
    const t = setInterval(refresh, 5000)
    return () => clearInterval(t)
  }, [token, refresh])

  if (!token) {
    return (
      <SignIn
        onToken={(t) => {
          setOpsToken(t)
          setTok(t)
        }}
      />
    )
  }
  if (!me) return <div className="solo muted">Loading…</div>

  return (
    <div className="ops">
      <header className="ops-head">
        <Logo size={32} />
        <div className="brand">Undo ops</div>
        <span className="muted">{me.partner}</span>
        <nav className="ops-tabs">
          {(['queue', 'fraud', 'webhooks'] as Tab[]).map((t) => (
            <button key={t} className={`pill ${tab === t ? 'pill-on' : ''}`} onClick={() => setTab(t)}>
              {t === 'queue' ? 'Cases' : t === 'fraud' ? `Fraud reports${summary?.fraud_open ? ` (${summary.fraud_open})` : ''}` : `Webhooks${summary?.failed_webhooks ? ` (${summary.failed_webhooks})` : ''}`}
            </button>
          ))}
        </nav>
        <span className="who">
          {me.staff} · {me.role}
          <button
            className="btn btn-quiet"
            onClick={() => {
              setOpsToken(null)
              setTok(null)
            }}
          >
            Sign out
          </button>
        </span>
      </header>
      <Tiles s={summary} />
      {tab === 'queue' && <Queue me={me} onChanged={refresh} />}
      {tab === 'fraud' && (
        <div className="queue-list">
          <Fraud onChanged={refresh} />
        </div>
      )}
      {tab === 'webhooks' && (
        <div className="queue-list">
          <Webhooks onChanged={refresh} />
        </div>
      )}
    </div>
  )
}
