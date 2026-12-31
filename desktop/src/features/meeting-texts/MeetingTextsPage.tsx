/** The texts of the user's meetings, searched on this computer. Nothing on this page goes to a chat or a model elsewhere. */
import { IconCalendarEvent, IconChevronDown, IconFileText, IconLock, IconSearch } from '@tabler/icons-react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router'
import { Badge, Button, Card, EmptyState, Input, PageHeader, Select, Skeleton, Spinner } from '@/components/ui'
import { api, errorMessage } from '@/lib/api'
import type { FoundMeetingText, MeetingText, MeetingTextPoint } from '@/lib/types'
import { cn, formatDay } from '@/lib/utils'

const ALL = '__all'
const FIRST = 4 // meetings of each kind shown at first
const KINDS: Record<MeetingTextPoint['kind'], string> = { task: 'Task', promise: 'Promise', decision: 'Decision', change: 'Changed wish', question: 'Open question' }
const LONG = 280 // letters that no longer fit into the five lines shown at first
const NEAR = 60 // letters of a passage that are looked up in the whole text

export function useMeetingTexts() {
  return useQuery({
    queryKey: ['meeting-texts'],
    queryFn: () => api.meetingTexts.list(),
    refetchInterval: (q) => (q.state.data?.enabled && q.state.data.ready < q.state.data.pieces ? 10_000 : false),
    staleTime: 60_000
  })
}

export function MeetingTextsPage() {
  const [params, setParams] = useSearchParams()
  const [asked, setAsked] = useState<{ text: string; everywhere: boolean } | null>(null)
  const [text, setText] = useState('')
  const project = params.get('project') ?? ''
  const all = useMeetingTexts()
  const found = useQuery({
    queryKey: ['meeting-texts', 'search', asked, project],
    queryFn: () => api.meetingTexts.find(asked!.text, project, asked!.everywhere),
    enabled: !!asked,
    placeholderData: keepPreviousData,
    gcTime: 0
  })

  const told = all.data
  const listed = (told?.meetings ?? []).filter((m) => !project || m.projects.includes(project))
  const waiting = told ? told.pieces - told.ready : 0

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto w-full max-w-[860px] px-4 pb-10 pt-6 sm:px-6">
        <PageHeader className="px-0 pb-0 pt-2" title="Meetings" description="Ask in your own words what was said, and when." />
        <p className="mt-2 flex items-center gap-1.5 text-xs text-fg-muted">
          <IconLock size={13} className="shrink-0 text-success" /> Searched on your computer. Nothing here goes to Claude.
        </p>
        <form
          className="mt-4 flex flex-col gap-2 sm:flex-row"
          onSubmit={(e) => {
            e.preventDefault()
            const query = text.trim()
            setAsked(query ? { text: query, everywhere: false } : null)
          }}
        >
          <Input
            size="lg"
            type="search"
            enterKeyHint="search"
            aria-label="Search your meetings"
            placeholder="What did we decide about the shop?"
            leftIcon={<IconSearch />}
            value={text}
            onChange={(e) => {
              setText(e.target.value)
              if (!e.target.value) setAsked(null)
            }}
          />
          <div className="flex gap-2">
            <Select
              aria-label="Project"
              className="h-10 min-w-0 flex-1 sm:w-48"
              value={project || ALL}
              onValueChange={(v) => setParams(v === ALL ? {} : { project: v }, { replace: true })}
              options={[{ value: ALL, label: 'All projects' }, ...(told?.projects ?? []).map((p) => ({ value: p, label: <span translate="no">{p}</span> }))]}
            />
            <Button type="submit" className="h-10" disabled={!text.trim()}>
              Search
            </Button>
          </div>
        </form>

        {waiting > 0 && (
          <p className="mt-3 text-xs text-fg-subtle">
            Still reading: {told!.ready} of {told!.pieces} passages can be found by meaning, the rest only by their words.
          </p>
        )}
        {told?.problem && <p className="mt-3 text-xs text-warning">{told.problem}</p>}

        <div className="mt-5 space-y-3">
          {all.isLoading || (asked && found.isLoading) ? (
            [0, 1, 2].map((i) => <Skeleton key={i} className="h-24 w-full rounded-xl" />)
          ) : all.isError ? (
            <EmptyState icon={<IconCalendarEvent />} title="Couldn't load your meetings" description={errorMessage(all.error)} />
          ) : !told?.enabled ? (
            <EmptyState icon={<IconCalendarEvent />} title="MeetingText texts are off" description="Turn them on in Settings, under Advanced." />
          ) : asked ? (
            found.isError ? (
              <EmptyState icon={<IconSearch />} title="Couldn't search" description={errorMessage(found.error)} />
            ) : (
              <>
                {!project && !!found.data?.within.length && (
                  <p className="text-xs text-fg-muted">
                    <span>Only in</span> <span translate="no">{found.data.within.join(', ')}</span>.{' '}
                    <button type="button" className="font-medium text-accent-text" onClick={() => setAsked({ ...asked, everywhere: true })}>
                      Search all projects
                    </button>
                  </p>
                )}
                {found.data?.results.length ? (
                  [false, true].map((spoken) => (
                    <Kind key={`${spoken} ${asked.text}`} spoken={spoken} meetings={found.data.results.filter((m) => m.spoken === spoken)} dim={found.isFetching} />
                  ))
                ) : (
                  <EmptyState icon={<IconSearch />} title="Nothing found" description="Try other words, or search all projects." />
                )}
              </>
            )
          ) : (
            listed.map((m) => <MeetingCard key={m.file} meeting={m} />)
          )}
        </div>
      </div>
    </div>
  )
}

function Kind({ spoken, meetings, dim }: { spoken: boolean; meetings: FoundMeetingText[]; dim: boolean }) {
  const [all, setAll] = useState(false)
  if (!meetings.length) return null
  return (
    <section className="space-y-3 pb-3">
      <h2 className="text-sm font-semibold text-fg-muted">{spoken ? 'What was said' : 'Notes'}</h2>
      {(all ? meetings : meetings.slice(0, FIRST)).map((m) => (
        <MeetingCard key={m.file} meeting={m} passages={m.passages} dim={dim} />
      ))}
      {!all && meetings.length > FIRST && (
        <Button variant="ghost" size="sm" onClick={() => setAll(true)}>
          Show all {meetings.length}
        </Button>
      )}
    </section>
  )
}

function Points({ points }: { points: MeetingTextPoint[] }) {
  if (!points.length) return null
  return (
    <div className="mb-2 rounded-lg bg-hover px-3 py-2">
      <p className="text-xs font-medium text-fg-muted">Agreed here, as the model on your computer read it</p>
      <ul className="mt-1 space-y-1.5 text-sm text-fg">
        {points.map((p) => (
          <li key={`${p.kind} ${p.text}`}>
            <Badge tone="neutral">{KINDS[p.kind]}</Badge>{' '}
            {(p.owner === 'me' || p.owner === 'unclear') && <span className="text-xs text-fg-subtle">{p.owner === 'me' ? 'Yours' : 'Nobody is named'}</span>}{' '}
            <span translate="no">{p.text}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function MeetingCard({ meeting, passages = [], dim }: { meeting: MeetingText; passages?: FoundMeetingText['passages']; dim?: boolean }) {
  const [near, setNear] = useState<string | null>(null) // the passage the whole text is opened at; '' for its start
  const [more, setMore] = useState(false)
  return (
    <Card className={cn('px-4 py-3.5 transition-opacity', dim && 'opacity-60')}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-md font-semibold text-fg">{meeting.day ? formatDay(meeting.day) : 'No date in the file'}</span>
        <span translate="no" className="min-w-0 truncate text-sm text-fg-muted">
          {[meeting.client, ...meeting.projects].filter(Boolean).join(' · ')}
        </span>
        <Badge tone={meeting.spoken ? 'info' : 'neutral'}>{meeting.spoken ? 'What was said' : 'Notes'}</Badge>
      </div>
      {!meeting.day && <p className="mt-0.5 text-xs text-fg-subtle">File last changed on {formatDay(meeting.saved)}</p>}
      {(more ? passages : passages.slice(0, 1)).map((p) => (
        <button key={p.text} type="button" onClick={() => setNear(p.text)} className="mt-2 block w-full rounded-lg bg-hover px-3 py-2 text-left">
          {p.heading && (
            <span translate="no" className="block text-xs font-medium text-fg-muted">
              {p.heading}
            </span>
          )}
          <span translate="no" className={cn('whitespace-pre-wrap break-words text-sm text-fg', !more && 'line-clamp-5')}>
            {p.text}
          </span>
        </button>
      ))}
      <div className="mt-2 flex flex-wrap items-center gap-x-4">
        {(passages.length > 1 || (passages[0]?.text.length ?? 0) > LONG) && (
          <button type="button" aria-expanded={more} onClick={() => setMore((o) => !o)} className="flex h-9 items-center gap-1 text-xs font-medium text-accent-text">
            <IconChevronDown size={13} className={cn('transition-transform', more && 'rotate-180')} />
            {more ? 'Show less' : 'Show more'}
          </button>
        )}
        <button
          type="button"
          aria-expanded={near !== null}
          onClick={() => setNear((n) => (n === null ? (passages[0]?.text ?? '') : null))}
          className="flex h-9 items-center gap-1 text-xs font-medium text-accent-text"
        >
          <IconFileText size={14} /> {near === null ? 'Open the text' : 'Close the text'}
        </button>
      </div>
      {near !== null && <WholeText key={near} file={meeting.file} near={near} />}
      <p translate="no" className="selectable break-all text-xs text-fg-subtle">
        {meeting.file}
      </p>
      {meeting.copies.length > 0 && (
        <p className="mt-1 text-xs text-fg-subtle">
          <span>Also saved as</span>{' '}
          <span translate="no" className="selectable break-all">
            {meeting.copies.join(', ')}
          </span>
        </p>
      )}
    </Card>
  )
}

function WholeText({ file, near }: { file: string; near: string }) {
  const whole = useQuery({ queryKey: ['meeting-texts', 'text', file], queryFn: () => api.meetingTexts.text(file), retry: false, gcTime: 0 })
  const mark = useRef<HTMLElement>(null)
  useEffect(() => {
    mark.current?.scrollIntoView({ block: 'center' })
  }, [whole.data])
  if (whole.isLoading) return <Spinner size={14} className="my-2" />
  if (whole.isError) return <p className="my-2 text-xs text-danger">{errorMessage(whole.error)}</p>
  const text = whole.data?.text ?? ''
  const start = near ? text.indexOf(near.slice(0, NEAR).split('\n')[0]) : -1
  const end = start < 0 ? 0 : start + (text.startsWith(near, start) ? near.length : near.slice(0, NEAR).split('\n')[0].length)
  return (
    <>
      <Points points={whole.data?.points ?? []} />
      <div translate="no" className="selectable mb-2 max-h-[60vh] overflow-y-auto whitespace-pre-wrap break-words rounded-lg border border-border px-3 py-2 text-sm text-fg">
        {start < 0 ? text : text.slice(0, start)}
        {start >= 0 && (
          <mark ref={mark} translate="no" className="rounded bg-accent/20 text-fg">
            {text.slice(start, end)}
          </mark>
        )}
        {start >= 0 && text.slice(end)}
      </div>
    </>
  )
}
