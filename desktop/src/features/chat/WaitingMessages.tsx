/** Messages written while the computer was out of reach. Short waits go out by themselves; after a long one the user decides. */
import { IconCloudOff } from '@tabler/icons-react'
import { Button } from '@/components/ui'
import { formatDateTime } from '@/lib/utils'
import { useChat } from '@/stores/chat'
import { useConnection } from '@/stores/connection'
import { isLate, MOST, useOutbox } from '@/stores/outbox'

export function WaitingMessages() {
  const open = useConnection((s) => s.socket === 'open')
  const sendWaiting = useChat((s) => s.sendWaiting)
  const settle = useOutbox((s) => s.settle)
  const all = useOutbox((s) => s.items)
  const unsaved = useOutbox((s) => s.unsaved)
  const items = all.filter((i) => !open || isLate(i))
  if (!items.length) return null
  return (
    <section aria-label="Messages that wait" className="mb-2 space-y-2 rounded-xl border border-border-strong bg-elevated px-3.5 py-2.5">
      <p className="flex items-center gap-1.5 text-xs text-fg-muted">
        <IconCloudOff size={14} className="shrink-0" />
        {open ? <span>Written a while ago and not sent yet. Should they still go?</span> : <span>Your computer can't be reached. These are kept on this device.</span>}
        <span translate="no" className={all.length >= MOST ? 'ml-auto text-warning' : 'ml-auto'}>
          {all.length} / {MOST}
        </span>
      </p>
      {all.length >= MOST && <p className="text-xs text-warning">No more messages fit. Send or delete some before you write the next one.</p>}
      {unsaved && <p className="text-xs text-warning">This browser doesn't store them. Keep this page open until they are sent.</p>}
      <div className="max-h-[40vh] space-y-2 overflow-y-auto">
      {items.map((i) => (
        <div key={i.op} className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <p className="min-w-0 flex-1 basis-48 text-sm text-fg">
            <span translate="no" className="line-clamp-2 whitespace-pre-wrap break-words">
              {i.text || i.attachments.join(', ')}
            </span>
            <span translate="no" className="text-xs text-fg-subtle">
              {formatDateTime(new Date(i.at).toISOString())}
            </span>
          </p>
          {open && (
            <Button size="md" variant="secondary" onClick={() => void sendWaiting(i.op, true)}>
              Send now
            </Button>
          )}
          <Button size="md" variant="ghost" onClick={() => settle(i.op)}>
            Delete
          </Button>
        </div>
      ))}
      </div>
    </section>
  )
}
