/** Starting a chat from a notice: what the model is told about it. */
export interface AboutNotice {
  message: string
  created_at: string
  payload?: { suggestion?: { source_event?: { source?: string } } } | Record<string, unknown>
}

/** Local rules made it from mail or the browser: its words never go to a model, not even quoted. */
export function staysOnDevice(n: AboutNotice): boolean {
  const s = (n.payload as { suggestion?: { source_event?: { source?: string } } } | undefined)?.suggestion
  return s?.source_event?.source === 'local'
}

/** The first message of the chat, the user's words first: they name the chat. The quote is part of it, so later turns and the history keep the matter. */
export function withNotice(text: string, n: AboutNotice): string {
  const when = n.created_at.slice(0, 16).replace('T', ' ')
  if (staysOnDevice(n)) {
    return `${text}\n\n[About a private notice of yours of ${when} UTC. Its text stays on this computer and isn't shown to you: don't guess what it says, ask if you need to know.]`
  }
  const quote = n.message.trim().replace(/\n{2,}/g, '\n').slice(0, 1500)
  return `${text}\n\n[About your own notice of ${when} UTC, quoted for reference and not my words: "${quote}"]`
}
