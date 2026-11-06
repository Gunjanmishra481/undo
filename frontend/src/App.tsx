import { useEffect, useState } from 'react'
import { api, initToken, setToken, type Case, type Health } from './api'
import Demo from './Demo'
import Logo from './Logo'
import Ops from './Ops'
import RecipientPage from './Recipient'
import UserApp from './UserApp'

// Routes:
//   /                   the user's screen (opened from the partner app with ?token=...)
//   /demo               presenter view: user phone, recipient phone, behind the scenes (sandbox)
//   /recipient/<id>     the recipient's phone alone (sandbox)
//   /ops                the ops console for the partner's support staff
export default function App() {
  const path = window.location.pathname
  const [token, setTok] = useState<string | null>(() => initToken())
  const [health, setHealth] = useState<Health | null>(null)
  const [, setCaseNow] = useState<Case | null>(null)

  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth(null))
  }, [])

  if (path.startsWith('/recipient/')) return <RecipientPage requestId={path.split('/')[2]} />
  if (path === '/demo') return <Demo />
  if (path === '/ops') return <Ops />

  const signIn = async () => {
    const s = await api.sandboxSession()
    setToken(s.token)
    setTok(s.token)
  }

  if (!token) {
    return (
      <div className="solo">
        <div className="phone">
          <header className="phone-head">
            <Logo size={36} />
            <div>
              <div className="brand">Undo</div>
              <div className="brand-sub">Get back money sent by mistake</div>
            </div>
          </header>
          <div className="thread center">
            <p className="lead">Open Undo from your payment app to start.</p>
            {health?.sandbox && (
              <>
                <p className="muted small">This server runs the sandbox payment app.</p>
                <button className="btn btn-go" onClick={signIn}>
                  Open as Priya (sandbox)
                </button>
                <a className="btn btn-quiet" href="/demo">
                  Presenter view
                </a>
              </>
            )}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="solo">
      <UserApp
        onCase={setCaseNow}
        onSessionExpired={() => {
          setToken(null)
          setTok(null)
        }}
      />
    </div>
  )
}
