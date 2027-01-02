/** Messages and missed calls the user's phone announced. They stay on this computer; a chat gets only what the user asks about. */
import { IconChevronDown, IconDeviceMobile, IconLock, IconPhoneOff } from '@tabler/icons-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import QRCode from 'qrcode'
import { useEffect, useState, type ReactNode } from 'react'
import { toast } from 'sonner'
import { Badge, Button, Card, ConfirmDialog, EmptyState, PageHeader, Skeleton, Spinner, Switch } from '@/components/ui'
import { api, errorMessage } from '@/lib/api'
import type { Handset, HandsetCall, HandsetChat, HandsetGap } from '@/lib/types'
import { cn, formatDateTime } from '@/lib/utils'

const APPS: Record<string, string> = { 'com.whatsapp': 'WhatsApp', 'com.google.android.apps.messaging': 'SMS' }
const DROPPED: Record<string, string> = { code: 'Codes', password: 'Passwords', link: 'Sign-in links', bank: 'Bank', payment: 'Payments' }

export function useHandset() {
  return useQuery({ queryKey: ['handset'], queryFn: () => api.handset.overview(), refetchInterval: (q) => (['code', 'connecting'].includes(q.state.data?.whatsapp?.state ?? '') ? 2_000 : q.state.data?.enabled ? 20_000 : false), staleTime: 1_000 })
}

export function HandsetPage() {
  const all = useHandset()
  const phone = all.data
  const open = phone?.calls.filter((c) => !c.settled_at) ?? []
  const settled = phone?.calls.filter((c) => c.settled_at) ?? []
  const dropped = Object.entries(phone?.dropped ?? {})

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto w-full max-w-[860px] px-4 pb-10 pt-6 sm:px-6">
        <PageHeader className="px-0 pb-0 pt-2" title="Phone" description="Messages and missed calls your phone announced." />
        <p className="mt-2 flex items-center gap-1.5 text-xs text-fg-muted">
          <IconLock size={13} className="shrink-0 text-success" /> Kept on your computer. Claude gets only what you ask about in the chat.
        </p>
        {all.isLoading ? (
          <Skeleton className="mt-5 h-24 w-full rounded-xl" />
        ) : all.isError ? (
          <EmptyState icon={<IconDeviceMobile />} title="Couldn't load what your phone announced" description={errorMessage(all.error)} />
        ) : !phone?.enabled ? (
          <EmptyState icon={<IconDeviceMobile />} title="Your phone isn't listened to" description="Turn it on in Settings, under Advanced." />
        ) : (
          <div className="mt-4 space-y-6">
            <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
              <Badge tone={phone.here ? 'success' : 'warning'}>{phone.here ? 'Phone connected' : 'Phone out of reach'}</Badge>
              {phone.heard_at && (
                <span>
                  <span>Last heard</span> <span translate="no">{formatDateTime(phone.heard_at)}</span>
                </span>
              )}
              {phone.problem && <span className="text-warning">{phone.problem}</span>}
            </div>
            {phone.whatsapp && <WhatsAppCard now={phone.whatsapp} days={phone.keep_days} />}
            {phone.whatsapp ? null : !phone.notified_at ? (
              <Card className="px-4 py-3 text-sm text-fg">
                The phone has never passed on a notification, so messages of WhatsApp can't be seen. Allow KDE Connect to read notifications in the phone's settings.
              </Card>
            ) : (
              !phone.heard_at && <Card className="px-4 py-3 text-sm text-fg">The phone passes on notifications, but none of the chosen apps had one yet.</Card>
            )}

            <Part title="Missed calls" count={open.length}>
              {open.length ? open.map((c) => <CallCard key={c.id} call={c} />) : <Nothing>No open missed calls.</Nothing>}
              {settled.length > 0 && (
                <Fold label="Settled calls">
                  {settled.map((c) => (
                    <CallCard key={c.id} call={c} />
                  ))}
                </Fold>
              )}
              <p className="text-xs text-fg-subtle">
                Calls you make can't be seen from here. A missed call is settled by itself only when the phone says that you answered a later one.
              </p>
            </Part>

            <Part title="Conversations" count={phone.chats.length}>
              {phone.chats.length ? phone.chats.map((c) => <ChatCard key={c.id} chat={c} />) : <Nothing>No messages yet.</Nothing>}
            </Part>

            <Part title="Breaks" count={phone.gaps.length}>
              <p className="text-xs text-fg-subtle">
                What was still showing on the phone came afterwards. What was read or cleared there during a break is missing here, and its number can't be known.
              </p>
              {phone.gaps.length ? phone.gaps.map((g) => <GapRow key={g.since} gap={g} />) : <Nothing>No breaks so far.</Nothing>}
            </Part>

            {dropped.length > 0 && (
              <Part title="Left out before saving">
                <div className="flex flex-wrap gap-2">
                  {dropped.map(([why, n]) => (
                    <Badge key={why} tone="neutral">
                      <span>{DROPPED[why] ?? why}</span> <span translate="no">{n}</span>
                    </Badge>
                  ))}
                </div>
              </Part>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

function Part({ title, count, children }: { title: string; count?: number; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h2 className="flex items-center gap-2 text-sm font-semibold text-fg">
        <span>{title}</span>
        {!!count && (
          <span translate="no" className="text-xs font-normal text-fg-muted">
            {count}
          </span>
        )}
      </h2>
      {children}
    </section>
  )
}

function Nothing({ children }: { children: ReactNode }) {
  return <p className="text-sm text-fg-muted">{children}</p>
}

function Fold({ label, children }: { label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="space-y-2">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex h-9 items-center gap-1 text-xs font-medium text-accent-text">
        <IconChevronDown size={13} className={cn('transition-transform', open && 'rotate-180')} /> <span>{label}</span>
      </button>
      {open && children}
    </div>
  )
}

/** WhatsApp as a linked device that only reads. Linking is the user's own act: the risk is said before the code is shown. */
function WhatsAppCard({ now, days }: { now: NonNullable<Handset['whatsapp']>; days: number }) {
  const queries = useQueryClient()
  const [earlier, setEarlier] = useState(false)
  const [image, setImage] = useState<string | null>(null)
  const [ending, setEnding] = useState(false)
  useEffect(() => {
    let gone = false
    if (!now.code) setImage(null)
    else void QRCode.toDataURL(now.code, { margin: 1, width: 440, errorCorrectionLevel: 'L', color: { dark: '#111114', light: '#ffffff' } }).then((url) => !gone && setImage(url))
    return () => {
      gone = true
    }
  }, [now.code])
  const done = { onSuccess: () => queries.invalidateQueries({ queryKey: ['handset'] }), onError: (e: unknown) => toast.error("Couldn't save that", { description: errorMessage(e) }) }
  const link = useMutation({ mutationFn: () => api.handset.linkWhatsApp(earlier), ...done })
  const unlink = useMutation({ mutationFn: () => api.handset.unlinkWhatsApp(), ...done })

  return (
    <Card className="space-y-3 px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <span translate="no" className="text-md font-semibold text-fg">
          WhatsApp
        </span>
        <Badge tone={now.state === 'connected' ? 'success' : 'neutral'}>{now.state === 'connected' ? 'Reading along' : now.state === 'off' ? 'Not linked' : now.state === 'code' ? 'Waiting for the scan' : 'Connecting…'}</Badge>
        {now.state !== 'off' && (
          <Button size="sm" variant="ghost" className="ml-auto" loading={unlink.isPending} onClick={() => (now.state === 'connected' ? setEnding(true) : unlink.mutate())}>
            {now.state === 'connected' ? 'End the link' : 'Cancel'}
          </Button>
        )}
      </div>
      {now.problem && <p className="text-sm text-warning">{now.problem}</p>}
      {now.state === 'connected' && <p className="text-sm text-fg-muted">New messages and your own answers arrive at once. Groups are not kept, and nothing is ever sent.</p>}
      {now.state === 'off' && (
        <>
          <p className="text-sm text-fg-muted">
            Link this computer like WhatsApp Web. It only reads chats with one person, your own answers too. This is not an official way in: WhatsApp can restrict or block your number.
          </p>
          <label className="flex items-center gap-2 text-sm text-fg">
            <Switch checked={earlier} onCheckedChange={setEarlier} />
            <span>{`Also take the messages of the last ${days} days`}</span>
          </label>
          <Button size="sm" variant="primary" loading={link.isPending} onClick={() => link.mutate()}>
            Show the code
          </Button>
        </>
      )}
      {now.state === 'code' && (
        <div className="flex flex-wrap items-center gap-4">
          <div className="flex size-[220px] shrink-0 items-center justify-center rounded-xl border border-border bg-white p-2.5">{image ? <img src={image} alt="QR code to link WhatsApp" className="size-full" /> : <Spinner />}</div>
          <p className="min-w-0 max-w-sm flex-1 text-sm text-fg-muted">On your phone open WhatsApp, the three dots, Linked devices, Link a device, and point it at this code. The code changes every few seconds.</p>
        </div>
      )}
      <ConfirmDialog
        open={ending}
        onOpenChange={setEnding}
        title="End the link with WhatsApp?"
        description="New messages are then no longer read along. What is kept already stays until its time is over."
        confirmLabel="End the link"
        onConfirm={() => unlink.mutate()}
      />
    </Card>
  )
}

function CallCard({ call }: { call: HandsetCall }) {
  const queries = useQueryClient()
  const settle = useMutation({
    mutationFn: (answer: 'returned' | 'no_need' | null) => api.handset.settle(call.id, answer),
    onSuccess: () => queries.invalidateQueries({ queryKey: ['handset'] }),
    onError: (e) => toast.error("Couldn't save that", { description: errorMessage(e) })
  })
  const how = { spoken: 'Called again and you answered', returned: 'You called back', no_need: 'No need to call back' }
  return (
    <Card className="px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <IconPhoneOff size={15} className="shrink-0 text-fg-muted" />
        <span translate="no" className="min-w-0 truncate text-md font-semibold text-fg">
          {call.name || `+${call.number}`}
        </span>
        {call.app && <Badge tone="neutral">{APPS[call.app] ?? call.app}</Badge>}
        <span translate="no" className="text-xs text-fg-muted">
          {formatDateTime(call.at)}
        </span>
      </div>
      {call.late && <p className="mt-1 text-xs text-fg-subtle">Arrived after a break, so the call was earlier.</p>}
      {call.wrote_at && (
        <p className="mt-1 text-xs text-fg-muted">
          <span>Wrote to you afterwards:</span> <span translate="no">{formatDateTime(call.wrote_at)}</span>
        </p>
      )}
      {call.settled_as ? (
        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-fg-muted">
          <span>{how[call.settled_as]}</span>
          <Button size="sm" variant="ghost" disabled={settle.isPending} onClick={() => settle.mutate(null)}>
            Undo
          </Button>
        </div>
      ) : (
        <div className="mt-2 flex flex-wrap gap-2">
          <Button size="sm" variant="secondary" disabled={settle.isPending} onClick={() => settle.mutate('returned')}>
            I called back
          </Button>
          <Button size="sm" variant="ghost" disabled={settle.isPending} onClick={() => settle.mutate('no_need')}>
            No need
          </Button>
        </div>
      )}
    </Card>
  )
}

function ChatCard({ chat }: { chat: HandsetChat }) {
  const [open, setOpen] = useState(false)
  const all = useQuery({ queryKey: ['handset', 'chat', chat.id, chat.last.id], queryFn: () => api.handset.chat(chat.id), enabled: open, gcTime: 0 })
  return (
    <Card className="px-4 py-3">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="block w-full text-left">
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span translate="no" className="min-w-0 truncate text-md font-semibold text-fg">
            {chat.name}
          </span>
          <Badge tone="neutral">{APPS[chat.app] ?? chat.app}</Badge>
          {chat.group && <Badge tone="neutral">Group</Badge>}
          <span translate="no" className="text-xs text-fg-muted">
            {formatDateTime(chat.last.at)}
          </span>
          <IconChevronDown size={14} className={cn('ml-auto text-fg-muted transition-transform', open && 'rotate-180')} />
        </span>
        {!open && (
          <span translate="no" className="mt-1 line-clamp-2 whitespace-pre-wrap break-words text-sm text-fg-muted">
            {chat.last.mine && <span translate="yes">You: </span>}
            {chat.last.text}
          </span>
        )}
      </button>
      {open &&
        (all.isLoading ? (
          <Spinner size={14} className="my-2" />
        ) : all.isError ? (
          <p className="mt-2 text-xs text-danger">{errorMessage(all.error)}</p>
        ) : (
          <ul className="mt-2 max-h-[60vh] space-y-2 overflow-y-auto">
            {all.data?.messages.map((m) => (
              <li key={m.id} className="rounded-lg bg-hover px-3 py-2">
                <span className="flex flex-wrap gap-x-2 text-xs text-fg-muted">
                  <span translate="no">{[!m.mine && (chat.group || m.who !== chat.name) ? m.who : '', formatDateTime(m.at)].filter(Boolean).join(' · ')}</span>
                  {m.mine && <span>You</span>}
                  {m.late && <span>came after a break</span>}
                </span>
                <span translate="no" className="selectable whitespace-pre-wrap break-words text-sm text-fg">
                  {m.text}
                </span>
              </li>
            ))}
          </ul>
        ))}
    </Card>
  )
}

function GapRow({ gap }: { gap: HandsetGap }) {
  return (
    <div className="rounded-lg border border-border px-3 py-2 text-xs text-fg-muted">
      <p className="text-fg">
        <span translate="no">{formatDateTime(gap.since)} – </span>
        {gap.till ? <span translate="no">{formatDateTime(gap.till)}</span> : <span>still going on</span>}
      </p>
      <p>{gap.why === 'off' ? 'The computer or Sentient was off or asleep.' : 'The phone was out of reach.'}</p>
      {gap.came_later > 0 && (
        <p>
          <span>Came afterwards:</span> <span translate="no">{gap.came_later}</span>
        </p>
      )}
    </div>
  )
}
