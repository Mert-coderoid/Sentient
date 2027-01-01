import { IconBell, IconChevronDown, IconMail, IconPaperclip, IconX } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Navigate, useParams } from 'react-router'
import { Spinner } from '@/components/ui'
import { restsOnSources } from '@/lib/aboutNotice'
import { api, errorMessage } from '@/lib/api'
import type { Notification } from '@/lib/types'
import { cn, formatDateTime, relativeTime } from '@/lib/utils'

/** The notice a new chat is about, shown above the message box until the first message is sent. */
export function AboutNoticeCard({ notice, onRemove }: { notice: Notification; onRemove: () => void }) {
  return (
    <div className="mb-2 flex items-start gap-2.5 rounded-xl border border-accent/25 bg-accent/[0.05] py-2.5 pl-3 pr-1.5">
      <IconBell size={16} className="mt-0.5 shrink-0 text-accent-text" />
      <div className="min-w-0 flex-1">
        <p className="line-clamp-4 whitespace-pre-wrap break-words text-sm text-fg">{notice.message}</p>
        <p className="mt-1 text-xs text-fg-subtle">{relativeTime(notice.created_at)}</p>
        {restsOnSources(notice) && <MailBehind noticeId={notice.id} />}
      </div>
      <button type="button" aria-label="Don't talk about this notice" onClick={onRemove} className="flex size-8 shrink-0 items-center justify-center rounded-lg text-fg-subtle hover:bg-hover hover:text-fg">
        <IconX size={15} />
      </button>
    </div>
  )
}

/** The mail itself, the same words the model is given, so an answer can be checked against it. */
function MailBehind({ noticeId }: { noticeId: string }) {
  const [open, setOpen] = useState(false)
  const mail = useQuery({ queryKey: ['notice-mail', noticeId], queryFn: () => api.notices.mail(noticeId), enabled: open, retry: false, gcTime: 0 })
  return (
    <div className="mt-1">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="-ml-1 flex h-9 items-center gap-1.5 rounded-lg px-1 text-xs font-medium text-accent-text">
        <IconMail size={14} /> Show the mail
        <IconChevronDown size={13} className={cn('transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div className="mt-1 max-h-[45vh] space-y-3 overflow-y-auto border-t border-border pt-3">
          {mail.isLoading && <Spinner size={14} />}
          {mail.isError && <p className="text-xs text-danger">{errorMessage(mail.error)}</p>}
          {mail.data?.messages.length === 0 && <p className="text-xs text-fg-subtle">No mail belongs to this notice, or it isn&apos;t in the mailbox anymore.</p>}
          {mail.data?.messages.map((m) => (
            <div key={`${m.at}${m.who}`} translate="no">
              <p className="text-xs font-medium text-fg-muted">
                {m.who} · {formatDateTime(m.at)}
              </p>
              <p className="selectable mt-1 whitespace-pre-wrap break-words text-sm text-fg">{m.text}</p>
              {m.files.map((f) => (
                <p key={f} className="mt-1 flex items-center gap-1 text-xs text-fg-subtle">
                  <IconPaperclip size={12} /> {f}
                </p>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

/** Links in older notices on the phone still name a page of its own. */
export function NoticeChat() {
  const { noticeId = '' } = useParams()
  return <Navigate to={`/chat?about=${encodeURIComponent(noticeId)}`} replace />
}
