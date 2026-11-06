import { useState } from 'react'
import type { Case } from './api'
import Presenter from './Presenter'
import Recipient from './Recipient'
import UserApp from './UserApp'

// Routes: /            presenter view (user phone + what happens behind the scenes)
//         /phone       the user's phone screen alone (open on a real phone)
//         /r/<token>   the recipient's page
export default function App() {
  const path = window.location.pathname
  const [caseNow, setCaseNow] = useState<Case | null>(null)

  if (path.startsWith('/r/')) return <Recipient token={path.slice(3)} />
  if (path === '/phone') {
    return (
      <div className="solo">
        <UserApp onCase={setCaseNow} />
      </div>
    )
  }
  return (
    <div className="stage">
      <UserApp onCase={setCaseNow} />
      <Presenter caseNow={caseNow} />
    </div>
  )
}
