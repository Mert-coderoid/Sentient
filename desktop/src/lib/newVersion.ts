import { toast } from 'sonner'

const ENTRY = /\/assets\/index-[^"']+\.js/

/** The program file a page starts from; its name changes with every version. */
export const entryOf = (html: string): string | undefined => ENTRY.exec(html)?.[0]

/** A window that stays open goes on running the interface it was opened with. Say so when the engine serves a newer one:
 *  reloading on its own could lose what is being written. */
export async function tellOfNewVersion(): Promise<void> {
  if (!location.protocol.startsWith('http') || !import.meta.env.PROD) return
  const running = entryOf([...document.scripts].map((s) => `"${s.src}"`).join(' '))
  const answer = await fetch('/', { cache: 'no-store' }).catch(() => null)
  const served = answer?.ok ? entryOf(await answer.text()) : undefined
  if (!running || !served || running === served) return
  toast('Sentient was updated', {
    id: 'new-version',
    description: 'This window still shows the earlier version.',
    duration: Infinity,
    action: { label: 'Reload', onClick: () => location.reload() }
  })
}
