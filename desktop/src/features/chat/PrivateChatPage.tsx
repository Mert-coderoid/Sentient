import { IconArrowUp, IconBell, IconChevronDown, IconLock, IconMail, IconPaperclip, IconPlayerStopFilled } from '@tabler/icons-react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { useParams } from 'react-router'
import { toast } from 'sonner'
import { EmptyState, Markdown, Skeleton, Spinner } from '@/components/ui'
import { useTouch } from '@/hooks/useNarrow'
import { api, errorMessage } from '@/lib/api'
import { cn, formatDateTime, relativeTime } from '@/lib/utils'

/** Talking about a private notice: the model on this computer reads the mail behind it and answers. */
export function PrivateChatPage() {
  const { noticeId = '' } = useParams()
  return <PrivateChat key={noticeId} noticeId={noticeId} />
}

function PrivateChat({ noticeId }: { noticeId: string }) {
  const qc = useQueryClient()
  const touch = useTouch()
  const key = ['private-chat', noticeId]
  const chat = useQuery({ queryKey: key, queryFn: () => api.privateChats.read(noticeId), retry: false })
  const [text, setText] = useState('')
  const [asked, setAsked] = useState<string | null>(null)
  const [answer, setAnswer] = useState('')
  const request = useRef<AbortController | null>(null)
  const end = useRef<HTMLDivElement>(null)

  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    // braces: newer browsers return a promise here, and React would call it as the clean-up
    end.current?.scrollIntoView({ block: 'end' })
  }, [chat.data?.messages.length, asked, answer])

  const ask = async () => {
    const question = text.trim()
    if (!question || asked) return
    setText('')
    setAsked(question)
    setAnswer('')
    const stop = new AbortController()
    request.current = stop
    try {
      await api.privateChats.ask(noticeId, question, (piece) => setAnswer((a) => a + piece), stop.signal)
    } catch (e) {
      if (!stop.signal.aborted) {
        setText(question)
        toast.error("Couldn't get an answer", { description: errorMessage(e) })
      }
    }
    await qc.invalidateQueries({ queryKey: key })
    setAsked(null)
  }

  if (chat.isError) {
    return (
      <div className="flex h-full items-center justify-center">
        <EmptyState icon={<IconBell />} title="This notice isn't there anymore" description={errorMessage(chat.error)} />
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-10 shrink-0 items-center gap-1.5 border-b border-border px-6 text-xs text-fg-muted">
        <IconLock size={13} className="shrink-0 text-success" />
        <span className="truncate">Private chat: a model on your computer answers, nothing goes to Claude.</span>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-[760px] space-y-5 px-6 pb-6 pt-5">
          {chat.data ? (
            <div className="rounded-xl border border-accent/25 bg-accent/[0.05] px-3.5 py-3">
              <p className="whitespace-pre-wrap break-words text-sm text-fg" translate="no">
                {chat.data.notice.message}
              </p>
              <p className="mt-1 text-xs text-fg-subtle">{relativeTime(chat.data.notice.created_at)}</p>
              <MailBehind noticeId={noticeId} />
            </div>
          ) : (
            <Skeleton className="h-24 w-full rounded-xl" />
          )}
          {chat.data?.messages.map((m) => <Said key={m.id} mine={m.role === 'user'} text={m.text} />)}
          {asked && <Said mine text={asked} />}
          {asked &&
            (answer ? (
              <Said text={answer} />
            ) : (
              <p className="flex items-center gap-2 text-sm text-fg-subtle">
                <Spinner size={14} /> Reading the mail on your computer…
              </p>
            ))}
          <div ref={end} />
        </div>
      </div>
      <div className="shrink-0 px-4 pb-4 pt-1 sm:px-6">
        <div className="mx-auto flex w-full max-w-[760px] items-end gap-2 rounded-2xl border border-border-strong bg-surface p-2 pl-3.5 focus-within:border-accent">
          <textarea
            value={text}
            rows={1}
            aria-label="Message"
            placeholder="Ask about this notice…"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== 'Enter' || e.shiftKey || touch || e.nativeEvent.isComposing) return
              e.preventDefault()
              void ask()
            }}
            className="field-sizing-content max-h-40 min-h-9 flex-1 resize-none bg-transparent py-1.5 text-md text-fg outline-none placeholder:text-fg-faint"
          />
          <button
            type="button"
            aria-label={asked ? 'Stop' : 'Send'}
            disabled={!asked && !text.trim()}
            onClick={() => (asked ? request.current?.abort() : void ask())}
            className="flex size-9 shrink-0 items-center justify-center rounded-full bg-accent text-accent-fg disabled:bg-active disabled:text-fg-faint"
          >
            {asked ? <IconPlayerStopFilled size={14} /> : <IconArrowUp size={17} stroke={2.4} />}
          </button>
        </div>
      </div>
    </div>
  )
}

function Said({ mine, text }: { mine?: boolean; text: string }) {
  if (!mine) return <Markdown className="text-md text-fg">{text}</Markdown>
  return (
    <div className="flex justify-end">
      <div translate="no" className="selectable max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md border border-border bg-elevated px-4 py-2.5 text-md text-fg">
        {text}
      </div>
    </div>
  )
}

/** The mail itself, so an answer can be checked against it. */
function MailBehind({ noticeId }: { noticeId: string }) {
  const [open, setOpen] = useState(false)
  const mail = useQuery({ queryKey: ['private-chat', noticeId, 'mail'], queryFn: () => api.privateChats.mail(noticeId), enabled: open, retry: false, gcTime: 0 })
  return (
    <div className="mt-2">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="-ml-1 flex h-9 items-center gap-1.5 rounded-lg px-1 text-xs font-medium text-accent-text">
        <IconMail size={14} /> Show the mail
        <IconChevronDown size={13} className={cn('transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div className="mt-1 space-y-3 border-t border-border pt-3">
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
