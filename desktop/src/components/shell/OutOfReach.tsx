/** The phone opened the interface while the computer can't be reached: what is written here goes out once it is back. */
import { useState } from 'react'
import { Button, Textarea } from '@/components/ui'
import { noRoom } from '@/stores/chat'
import { useOutbox } from '@/stores/outbox'
import { uid } from '@/lib/utils'
import { WaitingMessages } from '@/features/chat/WaitingMessages'

export function OutOfReach() {
  const [text, setText] = useState('')
  const keep = () => {
    if (!text.trim()) return
    if (!useOutbox.getState().add({ op: uid(), sessionId: null, text: text.trim(), attachments: [], at: Date.now() })) return noRoom()
    setText('')
  }
  return (
    <div className="flex h-full flex-col overflow-y-auto bg-app px-4 py-6">
      <div className="mx-auto w-full max-w-[640px] space-y-4">
        <h1 className="text-lg font-semibold text-fg">Your computer can't be reached</h1>
        <p className="text-sm text-fg-muted">It may be off or asleep, or Tailscale is off on this device. This page goes on by itself once it is back.</p>
        <WaitingMessages />
        <Textarea aria-label="Message for later" rows={4} placeholder="Write a message for later" value={text} onChange={(e) => setText(e.target.value)} />
        <Button size="md" className="h-10" disabled={!text.trim()} onClick={keep}>
          Keep it until then
        </Button>
        <p className="text-xs text-fg-subtle">Each message starts a chat of its own. After ten minutes you are asked first whether it should still go.</p>
      </div>
    </div>
  )
}
