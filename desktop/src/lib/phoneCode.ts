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

/** What went wrong, or null: the phone's own token is stored. */
export async function claimPhoneCode(code: string): Promise<string | null> {
  const baseUrl = window.location.origin
  try {
    const r = await fetch(`${baseUrl}/api/phone/claim`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code })
    })
    if (r.status === 403) return 'That code is wrong, used or too old. Get a new one with "sentient phone".'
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
