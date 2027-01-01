import '@fontsource-variable/inter'
import '@fontsource/jetbrains-mono/400.css'
import '@fontsource/jetbrains-mono/500.css'
import './styles/globals.css'
import './styles/phone.css'

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { prepareLanguage } from './i18n'
import { keepForOffline } from './lib/offline'
import { applyTheme } from './lib/theme'
import { useUI } from './stores/ui'

// First paint with the cached theme (config.ui takes over after bootstrap).
const { theme, accent } = useUI.getState()
applyTheme(theme, accent)

keepForOffline()

void prepareLanguage().finally(() =>
  createRoot(document.getElementById('root') as HTMLElement).render(
    <StrictMode>
      <App />
    </StrictMode>
  )
)
