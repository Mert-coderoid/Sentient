import { toast } from 'sonner'
import { setDictionary, translate } from './translate'

const KEY = 'sentient.language'
const DICTIONARIES: Record<string, () => Promise<{ default: Record<string, string> }>> = { tr: () => import('./tr.json') }

/** Before the first paint: the language the assistant speaks, as last seen here or as the engine says. */
export async function prepareLanguage(): Promise<void> {
  const language = localStorage.getItem(KEY) ?? (await fromEngine())
  const load = DICTIONARIES[language]
  if (!load) return
  setDictionary((await load()).default)
  document.documentElement.lang = language
  for (const kind of ['success', 'error', 'info', 'warning', 'message', 'loading'] as const) {
    const show = toast[kind] as (message: unknown, data?: Record<string, unknown>) => string | number
    ;(toast as unknown as Record<string, unknown>)[kind] = (message: unknown, data?: Record<string, unknown>) =>
      show(said(message), data && { ...data, description: said(data.description), action: labelled(data.action), cancel: labelled(data.cancel) })
  }
}

const said = (v: unknown) => (typeof v === 'string' ? translate(v) : v)
const labelled = (v: unknown) => (v && typeof v === 'object' && 'label' in v ? { ...v, label: said(v.label) } : v)

/** Called when the settings are read. Another language shows after a reload. */
export function rememberLanguage(code: string | undefined): void {
  const language = (code || 'en').split('-')[0]
  const before = localStorage.getItem(KEY)
  localStorage.setItem(KEY, language)
  const shown = document.documentElement.lang.split('-')[0] || 'en'
  if (before !== language && shown !== language && (DICTIONARIES[language] || DICTIONARIES[shown])) location.reload()
}

async function fromEngine(): Promise<string> {
  if (!location.protocol.startsWith('http')) return 'en'
  try {
    const health = (await (await fetch('/api/health', { signal: AbortSignal.timeout(2000) })).json()) as { language?: string }
    return (health.language || 'en').split('-')[0]
  } catch {
    return 'en'
  }
}
