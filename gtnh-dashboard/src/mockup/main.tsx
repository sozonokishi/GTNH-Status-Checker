import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './mockup.css'
import Dashboard from './Dashboard'
import { loadIcons } from './icons'

loadIcons().then(() =>
  createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Dashboard />
  </StrictMode>,
  ),
)
