/** Connecting a phone's browser with the one-time code from `sentient phone`. */
const STORAGE_KEY = 'sentient.connection'

/** The code in `#/?code=12345678`, or in the address a notice opened. */
export function codeInAddress(hash: string): string | null {
  return new URLSearchParams(hash.split('?')[1] ?? '').get('code')?.match(/^\d{8}$/)?.[0] ?? null
}

/** Where to go once connected: the page that was asked for, without the code. */
export function addressWithoutCode(hash: string): string {
  const [path, query] = hash.split('?')
  const left = new URLSearchParams(query ?? '')
  left.delete('code')
  return (path || '#/') + (left.size ? `?${left}` : '')
}

/** Asks the computer to send a code to the phone. What to do next, and whether one is on its way. */
export async function askForCode(): Promise<{ sent: boolean; text: string }> {
  try {
    const r = await fetch(`${window.location.origin}/api/phone/ask`, { method: 'POST' })
    if (r.status === 429) return { sent: false, text: 'Too many codes were asked for. Wait ten minutes.' }
    if (r.status === 503)
      return {
        sent: false,
        text: 'Your computer has no open way to this phone: neither KDE Connect nor ntfy. Read a code on the computer with "sentient phone".'
      }
    if (!r.ok) return { sent: false, text: "Couldn't connect. Try again." }
    const { way } = (await r.json()) as { way: string }
    return {
      sent: true,
      text:
        way === 'kdeconnect'
          ? "The code is on your phone's clipboard. Paste it here."
          : 'The code came to your phone as a notice.'
    }
  } catch {
    return { sent: false, text: "Can't reach your computer. Is Tailscale on?" }
  }
}

/** What went wrong, or null: the phone's own token is stored. */
export async function claimPhoneCode(code: string): Promise<string | null> {
  const baseUrl = window.location.origin
  try {
    const r = await fetch(`${baseUrl}/api/phone/claim`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code })
    })
    if (r.status === 403) return 'That code is wrong, used or too old. Get a new one.'
    if (!r.ok) return "Couldn't connect. Try again."
    const { token } = (await r.json()) as { token: string }
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ baseUrl, token }))
    return null
  } catch {
    return "Can't reach your computer. Is Tailscale on?"
  }
}

export function leaveCodePage(): void {
  window.history.replaceState(null, '', window.location.pathname + addressWithoutCode(window.location.hash))
  window.location.reload()
}
