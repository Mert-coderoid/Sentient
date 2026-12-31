import { IconBell, IconLock, IconX } from '@tabler/icons-react'
import { staysOnDevice } from '@/lib/aboutNotice'
import type { Notification } from '@/lib/types'
import { relativeTime } from '@/lib/utils'

/** The notice a new chat is about, shown above the message box until the first message is sent. */
export function AboutNoticeCard({ notice, onRemove }: { notice: Notification; onRemove: () => void }) {
  return (
    <div className="mb-2 flex items-start gap-2.5 rounded-xl border border-accent/25 bg-accent/[0.05] py-2.5 pl-3 pr-1.5">
      <IconBell size={16} className="mt-0.5 shrink-0 text-accent-text" />
      <div className="min-w-0 flex-1">
        <p className="line-clamp-4 whitespace-pre-wrap break-words text-sm text-fg">{notice.message}</p>
        <p className="mt-1 flex items-center gap-1 text-xs text-fg-subtle">
          {staysOnDevice(notice) ? (
            <>
              <IconLock size={12} className="shrink-0" /> Only you see this text. The model isn&apos;t shown it.
            </>
          ) : (
            relativeTime(notice.created_at)
          )}
        </p>
      </div>
      <button type="button" aria-label="Don't talk about this notice" onClick={onRemove} className="flex size-8 shrink-0 items-center justify-center rounded-lg text-fg-subtle hover:bg-hover hover:text-fg">
        <IconX size={15} />
      </button>
    </div>
  )
}
