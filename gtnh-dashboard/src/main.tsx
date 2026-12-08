import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './dashboard/dashboard.css'
import Dashboard from './dashboard/Dashboard'
import { loadIcons } from './dashboard/icons'

// Icons first, so the first render already has them.
void loadIcons().then(() =>
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <Dashboard />
    </StrictMode>,
  ),
)
