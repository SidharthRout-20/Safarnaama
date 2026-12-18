import '@fontsource-variable/inter'
import { ShellProvider } from '@appcore/web/ui'
import { track as vercelTrack } from '@vercel/analytics'
import { Analytics } from '@vercel/analytics/react'
import { SpeedInsights } from '@vercel/speed-insights/react'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { setTracker } from './analytics'
import SafarnamaApp from './App'
import './styles/app.css'

// Vercel Web Analytics (page views and the product events in analytics.js) and Speed Insights: on the standalone
// site only. No cookies; both send nothing outside a Vercel deployment.
setTracker(vercelTrack)

// Safarnaama on its own site: mounted at the root, plain light / dark control, no portfolio links.
createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ShellProvider>
      <SafarnamaApp basePath="" />
    </ShellProvider>
    <Analytics />
    <SpeedInsights />
  </StrictMode>,
)
