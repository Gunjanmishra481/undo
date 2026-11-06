import { useEffect, useState } from 'react'
import { api, rupees, type CollectView } from './api'

// The recipient's phone in the sandbox payment app: a UPI collect request to pay back.
export function RecipientPhone({ requestId, compact = false }: { requestId: string; compact?: boolean }) {
  const [v, setV] = useState<CollectView | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    const load = () => api.recipient(requestId).then(setV).catch((e) => setError(e.message))
    load()
    const t = setInterval(load, 2000)
    return () => clearInterval(t)
  }, [requestId])

  async function act(action: 'pay' | 'decline') {
    setBusy(true)
    try {
      setV(await api.recipientAct(requestId, action))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={compact ? 'mini-phone' : 'phone recipient'}>
      <header className="phone-head">
        <div className="paytm-dot">₹</div>
        <div>
          <div className="brand">Payment request</div>
          <div className="brand-sub">Sandbox payment app · recipient’s phone</div>
        </div>
      </header>
      <div className="thread">
        {!v && !error && <div className="muted">Loading…</div>}
        {v && v.status === 'pending' && (
          <div className="request">
            <div className="request-amount">{rupees(v.amount_paise)}</div>
            <p>
              requested back: this money reached you by mistake.
              {v.reminders > 0 && <span className="muted"> Reminder {v.reminders}.</span>}
            </p>
            <p className="muted small">{v.note}</p>
            <div className="actions">
              <button className="btn btn-go" disabled={busy} onClick={() => act('pay')}>
                Pay {rupees(v.amount_paise)}
              </button>
              <button className="btn btn-quiet" disabled={busy} onClick={() => act('decline')}>
                Decline
              </button>
            </div>
          </div>
        )}
        {v && v.status === 'paid' && (
          <div className="done">
            <div className="done-amount">Returned</div>
            <div>{rupees(v.amount_paise)} sent back. Thank you.</div>
          </div>
        )}
        {v && v.status === 'declined' && <div className="event">You declined this request.</div>}
        {error && <div className="error">{error}</div>}
      </div>
    </div>
  )
}

export default function RecipientPage({ requestId }: { requestId: string }) {
  return (
    <div className="solo">
      <RecipientPhone requestId={requestId} />
    </div>
  )
}
