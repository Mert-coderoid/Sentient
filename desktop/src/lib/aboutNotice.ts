/** Starting a chat from a notice: what the model is told about it. */
export interface AboutNotice {
  id: string
  message: string
  created_at: string
  payload?: Record<string, unknown>
}

/** Made from the user's own sources: there is something behind it to open. */
export function restsOnSources(n: AboutNotice): boolean {
  const s = (n.payload as { suggestion?: { source_event?: { source?: string } } } | undefined)?.suggestion
  return ['local', 'signals'].includes(s?.source_event?.source ?? '')
}

/** The first message of the chat, the user's words first: they name the chat. The quote is part of it, so later turns and the history keep the matter. */
export function withNotice(text: string, n: AboutNotice): string {
  const when = n.created_at.slice(0, 16).replace('T', ' ')
  const quote = n.message.trim().replace(/\n{2,}/g, '\n').slice(0, 1500)
  const behind = restsOnSources(n) ? ` What it rests on, and whether it is settled by now: open_source with ref "notice:${n.id}".` : ''
  return `${text}\n\n[About your own notice of ${when} UTC, quoted for reference and not my words: "${quote}"${behind}]`
}
