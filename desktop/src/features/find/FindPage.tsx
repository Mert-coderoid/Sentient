/** One search over everything on the user's computer, what is new since they last looked, and where each project was left. */
import { IconCheck, IconFileText, IconLock, IconSearch } from '@tabler/icons-react'
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router'
import { toast } from 'sonner'
import { Badge, Button, Card, EmptyState, Input, PageHeader, Select, Skeleton, Spinner } from '@/components/ui'
import { useDuties } from '@/features/duties/DutiesPage'
import { projectsOf } from '@/features/duties/duties'
import { useMeetingTexts } from '@/features/meeting-texts/MeetingTextsPage'
import { api, errorMessage } from '@/lib/api'
import type { FindAsk, FoundItem, FoundSource, LeftOff } from '@/lib/types'
import { formatDateTime, formatDay } from '@/lib/utils'
import { GooglePhotosButton, PhotoTile } from '@/features/photos/Photos'
import { googleLink } from '@/features/photos/photos'
import { groupsFor, merged } from './find'

const ALL = '__all'
const FIRST = 15
const NEWS = 6
const SOURCES: Record<FoundSource, string> = {
  file: 'Journals and notes', memory: 'Memory', duty: 'Open matters', event: 'What happened', calendar: 'Calendar', chat: 'Chat', meeting: 'Meeting',
  phone: 'Phone', session: 'Coding session', mail: 'Mail', document: 'Document',
  note: 'Joplin note', task: 'Odoo task', commit: 'Git commit', photo: 'Photo'
}
const KINDS: Record<string, string> = { open: 'Still open', closed: 'Closed', done: 'Done', dropped: 'Dropped' }

export function FindPage() {
  const [text, setText] = useState('')
  const [narrow, setNarrow] = useState({ project: '', person: '', since: '', until: '', source: '' })
  const [asked, setAsked] = useState('')
  const leftOff = useQuery({ queryKey: ['find', 'left-off'], queryFn: () => api.find.leftOff(), staleTime: 60_000 })
  const projects = [...new Set([...projectsOf(useDuties().data ?? []), ...(useMeetingTexts().data?.projects ?? []), ...(leftOff.data ?? []).map((p) => p.project)])].sort((a, b) => a.localeCompare(b))
  const set = (part: Partial<typeof narrow>) => setNarrow((n) => ({ ...n, ...part }))

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto w-full max-w-[860px] px-4 pb-10 pt-6 sm:px-6">
        <PageHeader className="px-0 pb-0 pt-2" title="Find" description="Notes, mails, meetings, sessions, chats and memories in one search." />
        <p className="mt-2 flex items-center gap-1.5 text-xs text-fg-muted">
          <IconLock size={13} className="shrink-0 text-success" /> Searched on your computer. Nothing here goes to Claude.
        </p>
        <form
          className="mt-4 space-y-2"
          onSubmit={(e) => {
            e.preventDefault()
            setAsked(text.trim())
          }}
        >
          <div className="flex gap-2">
            <Input
              size="lg"
              type="search"
              enterKeyHint="search"
              aria-label="Search everything"
              placeholder="What are you looking for?"
              leftIcon={<IconSearch />}
              value={text}
              onChange={(e) => {
                setText(e.target.value)
                if (!e.target.value) setAsked('')
              }}
            />
            <Button type="submit" className="h-10" disabled={!text.trim()}>
              Search
            </Button>
          </div>
          <div className="grid grid-cols-2 items-end gap-2 sm:grid-cols-5">
            <Select
              aria-label="Project"
              className="h-10 min-w-0"
              value={narrow.project || ALL}
              onValueChange={(v) => set({ project: v === ALL ? '' : v })}
              options={[{ value: ALL, label: 'All projects' }, ...projects.map((p) => ({ value: p, label: <span translate="no">{p}</span> }))]}
            />
            <Select
              aria-label="Where to look"
              className="h-10 min-w-0"
              value={narrow.source || ALL}
              onValueChange={(v) => set({ source: v === ALL ? '' : v })}
              options={[{ value: ALL, label: 'Everywhere' }, ...Object.entries(SOURCES).map(([value, label]) => ({ value, label }))]}
            />
            <Input aria-label="Person" placeholder="Person" className="col-span-2 sm:col-span-1" value={narrow.person} onChange={(e) => set({ person: e.target.value })} />
            <label className="min-w-0 text-xs text-fg-subtle">
              <span className="mb-1 block">From day</span>
              <Input type="date" value={narrow.since} onChange={(e) => set({ since: e.target.value })} />
            </label>
            <label className="min-w-0 text-xs text-fg-subtle">
              <span className="mb-1 block">Until day</span>
              <Input type="date" value={narrow.until} onChange={(e) => set({ until: e.target.value })} />
            </label>
          </div>
        </form>
        {asked ? (
          <Results key={asked} ask={{ query: asked, project: narrow.project, person: narrow.person.trim(), since: narrow.since || null, until: narrow.until || null }} source={narrow.source} />
        ) : (
          <>
            <News />
            <LeftOffPart projects={leftOff.data} loading={leftOff.isLoading} error={leftOff.error} />
          </>
        )}
      </div>
    </div>
  )
}

function Results({ ask, source }: { ask: FindAsk; source: string }) {
  const [shown, setShown] = useState(FIRST)
  const groups = groupsFor(source)
  const answers = useQueries({
    queries: groups.map((sources) => ({ queryKey: ['find', ask, sources], queryFn: () => api.find.search({ ...ask, sources }), retry: false, gcTime: 0, staleTime: 60_000 }))
  })
  const all = merged(answers.map((a) => a.data?.results))
  const items = all.filter((i) => i.source !== 'photo')
  const photos = all.filter((i) => i.source === 'photo')
  const photo = useQuery({ queryKey: ['photos'], queryFn: () => api.photos.overview(), staleTime: 300_000 })
  const google = photo.data?.google_photos && (!source || source === 'photo')
  const waiting = groups.filter((_, i) => answers[i].isLoading)
  const failed = [
    ...answers.flatMap((a) => Object.keys(a.data?.unavailable ?? {}) as FoundSource[]),
    ...groups.flatMap((g, i) => (answers[i].isError ? g : []))
  ]
  const off = answers.flatMap((a) => a.data?.off ?? [])
  return (
    <div className="mt-5 space-y-3">
      {waiting.length > 0 && items.length > 0 && (
        <p className="flex items-center gap-2 text-xs text-fg-muted">
          <Spinner size={12} /> <span>Still looking in:</span> <Names sources={waiting.flat()} />
        </p>
      )}
      {failed.length > 0 && (
        <p className="text-xs text-warning">
          <span>Couldn't be read, so it may hold more:</span> <Names sources={failed} />
        </p>
      )}
      {(photos.length > 0 || google) && (
        <div className="space-y-2.5">
          {photos.length > 0 && (
            <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-6">
              {photos.slice(0, source ? 20 : 6).map((p) => (
                <PhotoTile key={p.id} id={p.open.photo as string} day={p.at} />
              ))}
            </div>
          )}
          {google && <GooglePhotosButton url={googleLink(ask.query)} />}
        </div>
      )}
      {items.length > 0 && !waiting.length && items.every((i) => i.near) && (
        <p className="text-sm text-fg-muted">Your words are in none of these. They are only the closest in meaning.</p>
      )}
      {items.slice(0, shown).map((i, n) => (
        <Found key={`${i.source} ${i.at} ${n}`} item={i} />
      ))}
      {items.length > shown && (
        <Button variant="ghost" size="md" onClick={() => setShown((s) => s + FIRST)}>
          Show more
        </Button>
      )}
      {!items.length && waiting.length > 0 && [0, 1, 2].map((i) => <Skeleton key={i} className="h-20 w-full rounded-xl" />)}
      {!all.length && !waiting.length && <EmptyState icon={<IconSearch />} title="Nothing found" description="Try fewer or other words, or a longer time." />}
      {off.length > 0 && !waiting.length && (
        <p className="text-xs text-fg-subtle">
          <span>Turned off in the settings:</span> <Names sources={off} />
        </p>
      )}
    </div>
  )
}

function Names({ sources }: { sources: FoundSource[] }) {
  return (
    <span className="inline-flex flex-wrap gap-x-2">
      {sources.map((s) => (
        <span key={s}>{SOURCES[s]}</span>
      ))}
    </span>
  )
}

function When({ at }: { at: string }) {
  return at ? <span translate="no">{at.length <= 10 ? formatDay(at) : formatDateTime(at)}</span> : null
}

function Found({ item }: { item: FoundItem }) {
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const path = item.open.path as string | undefined
  return (
    <Card className="px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-fg-muted">
        <Badge tone="neutral">{SOURCES[item.source]}</Badge>
        {KINDS[item.kind] && <span>{KINDS[item.kind]}</span>}
        {item.near && <span>Close in meaning</span>}
        <When at={item.at} />
        {(item.project || item.person) && (
          <span translate="no" className="min-w-0 truncate">
            {[item.project, item.person].filter(Boolean).join(' · ')}
          </span>
        )}
        {item.private && <IconLock size={13} className="shrink-0 text-success" title="Only you see this. It never goes to Claude." />}
      </div>
      {item.title && (
        <p translate="no" className="mt-1.5 break-words text-sm font-medium text-fg">
          {item.title}
        </p>
      )}
      {item.text && (
        <p translate="no" className="selectable mt-1 whitespace-pre-wrap break-words text-sm text-fg">
          {item.text}
        </p>
      )}
      {(path || Object.keys(item.open).length > 0) && (
        <button
          type="button"
          aria-expanded={path ? undefined : open}
          onClick={() => (path ? void navigate(path) : setOpen((o) => !o))}
          className="flex h-10 items-center gap-1 text-xs font-medium text-accent-text"
        >
          <IconFileText size={14} /> {open ? 'Close the original' : 'Open the original'}
        </button>
      )}
      {open && <Original where={item.open} />}
    </Card>
  )
}

function Original({ where }: { where: FoundItem['open'] }) {
  const whole = useQuery({ queryKey: ['find', 'open', where], queryFn: () => api.find.open(where), retry: false, gcTime: 0 })
  if (whole.isLoading) return <Spinner size={14} className="my-2" />
  if (whole.isError) return <p className="my-2 text-xs text-danger">{errorMessage(whole.error)}</p>
  return (
    <div translate="no" className="selectable mb-2 max-h-[60vh] overflow-y-auto whitespace-pre-wrap break-words rounded-lg border border-border px-3 py-2 text-sm text-fg">
      {whole.data?.text}
    </div>
  )
}

function Part({ title, side, children }: { title: string; side?: ReactNode; children: ReactNode }) {
  return (
    <section className="mt-6 space-y-3">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-fg">{title}</h2>
        {side}
      </div>
      {children}
    </section>
  )
}

function News() {
  const queries = useQueryClient()
  const [all, setAll] = useState(false)
  const news = useQuery({ queryKey: ['find', 'news'], queryFn: () => api.find.news(), staleTime: 30_000 })
  const looked = useMutation({
    mutationFn: () => api.find.looked(news.data!.until),
    onSuccess: () => queries.invalidateQueries({ queryKey: ['find', 'news'] }),
    onError: (e) => toast.error("Couldn't save that", { description: errorMessage(e) })
  })
  const items = news.data?.items ?? []
  return (
    <Part
      title="New since you last looked"
      side={
        items.length > 0 && (
          <Button size="md" variant="ghost" disabled={looked.isPending} onClick={() => looked.mutate()}>
            <IconCheck size={14} /> I've seen it
          </Button>
        )
      }
    >
      {news.isLoading ? (
        <Skeleton className="h-20 w-full rounded-xl" />
      ) : news.isError ? (
        <p className="text-xs text-danger">{errorMessage(news.error)}</p>
      ) : (
        <>
          <p className="text-xs text-fg-subtle">
            <span>Since</span> <When at={news.data!.since} />
          </p>
          {!items.length && <p className="text-sm text-fg-muted">Nothing new.</p>}
          {(all ? items : items.slice(0, NEWS)).map((i, n) => (
            <Found key={`${i.source} ${i.at} ${n}`} item={i} />
          ))}
          {news.data!.more.length > 0 && (all || items.length <= NEWS) && (
            <p className="text-xs text-fg-subtle">
              <span>There is more than this list shows in:</span> <Names sources={news.data!.more} />
            </p>
          )}
          {!all && items.length > NEWS && (
            <Button variant="ghost" size="md" onClick={() => setAll(true)}>
              Show all {items.length}
            </Button>
          )}
        </>
      )}
    </Part>
  )
}

function LeftOffPart({ projects, loading, error }: { projects?: LeftOff[]; loading: boolean; error: unknown }) {
  return (
    <Part title="Where you left off">
      {loading && <Skeleton className="h-20 w-full rounded-xl" />}
      {!!error && <p className="text-xs text-danger">{errorMessage(error)}</p>}
      {projects?.length === 0 && <p className="text-sm text-fg-muted">No project was worked on in the last month.</p>}
      {projects?.map((p) => (
        <LeftOffCard key={p.project} left={p} />
      ))}
    </Part>
  )
}

function LeftOffCard({ left }: { left: LeftOff }) {
  const [open, setOpen] = useState(false)
  return (
    <Card className="px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-fg-muted">
        <span translate="no" className="text-sm font-semibold text-fg">
          {left.project}
        </span>
        <When at={left.at} />
        {left.private && <IconLock size={13} className="shrink-0 text-success" title="Only you see this. It never goes to Claude." />}
      </div>
      <Line label="You asked last" text={left.session?.text} />
      <Line label="The answer" text={left.session?.answer} />
      <Line label="Last commit" text={left.commit?.text} />
      <Line label="Still open" text={left.duties.slice(0, 3).join('\n')} />
      {left.session && (
        <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex h-10 items-center gap-1 text-xs font-medium text-accent-text">
          <IconFileText size={14} /> {open ? 'Close the original' : 'Open the original'}
        </button>
      )}
      {open && left.session && <Original where={left.session.open} />}
    </Card>
  )
}

function Line({ label, text }: { label: string; text?: string }) {
  if (!text) return null
  return (
    <p className="mt-1.5 text-sm text-fg">
      <span className="block text-xs text-fg-subtle">{label}</span>
      <span translate="no" className="selectable line-clamp-4 whitespace-pre-wrap break-words">
        {text}
      </span>
    </p>
  )
}
