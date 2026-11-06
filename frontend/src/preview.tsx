// Phone preview build: the real web app with the API simulated in the page (see mock/server.ts).
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'
import Demo from './Demo'
import { FOLLOWUP_SECONDS, installPreviewServer } from './mock/server'

installPreviewServer()

function Preview() {
  return (
    <>
      <div className="preview-banner">
        <b>Undo preview</b> · everything runs in this page, with a simulated payment app. Tap the suggestion to start. The
        follow-up fires after {FOLLOWUP_SECONDS} seconds; the recipient’s phone appears below once the request is sent.
      </div>
      <Demo />
    </>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Preview />
  </StrictMode>,
)
