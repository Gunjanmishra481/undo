import { useEffect, useState } from 'react'
import { api, type RecipientView } from './api'

// The page the recipient opens from the return-request link.
export default function Recipient({ token }: { token: string }) {
  const [v, setV] = useState<RecipientView | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    const load = () => api.recipient(token).then(setV).catch((e) => setError(e.message))
    load()
    const t = setInterval(load, 1500)
    return () => clearInterval(t)
  }, [token])

  async function giveBack() {
    if (v?.pay_url) {
      window.open(v.pay_url, '_blank') // Paytm sandbox link; this page updates once it is paid
      return
    }
    setBusy(true)
    try {
      setV(await api.recipientReturn(token))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const date = v ? new Date(v.sent_on).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' }) : ''

  return (
    <div className="solo">
      <div className="phone recipient">
        <header className="phone-head">
          <div className="paytm-dot">P</div>
          <div>
            <div className="brand">Paytm</div>
            <div className="brand-sub">Payment request · hackathon demo</div>
          </div>
        </header>
        <div className="thread">
          {!v && !error && <div className="muted">Loading…</div>}
          {v && !v.requested && !v.returned && <div className="bubble bot">Nothing to do here yet.</div>}
          {v && v.requested && (
            <div className="request">
              <div className="request-amount">{v.amount}</div>
              <p>
                reached your account by mistake on {date}. It was meant for someone else, who is asking for it back.
              </p>
              <button className="btn btn-go big" disabled={busy} onClick={giveBack}>
                Return {v.amount}
              </button>
              <p className="muted small">Case {v.case_id}. Returning it closes the case and the dispute.</p>
            </div>
          )}
          {v?.returned && (
            <div className="done">
              <div className="done-amount">Thank you</div>
              <div>{v.amount} has been returned. Nothing else is needed from you.</div>
            </div>
          )}
          {error && <div className="error">{error}</div>}
        </div>
      </div>
    </div>
  )
}
