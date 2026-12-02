import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { installLuminaUmami, trackLuminaEvent } from './analytics/umami.ts'
import { installGlobalClientLogCapture } from './utils/clientLog.ts'
import { openBoxLink } from './stores/luminaBoxMaterialNavigation.ts'

const followHash = () => openBoxLink(window.location.hash)
followHash()
window.addEventListener('hashchange', followHash)
const desktop = (window as Window & { electronAPI?: { onBoxNavigate?: (listener: (hash: string) => void) => () => void } }).electronAPI
const removeDesktopListener = desktop?.onBoxNavigate?.(openBoxLink)
if (import.meta.hot) import.meta.hot.dispose(() => {
  window.removeEventListener('hashchange', followHash)
  removeDesktopListener?.()
})
installGlobalClientLogCapture()
installLuminaUmami()
trackLuminaEvent("lumina_app_open")

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
