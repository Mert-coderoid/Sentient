/** Everything open between the user and others, as the assistant keeps track of it. Private ones are shown here and to no model. */
import { IconChecklist, IconChevronDown, IconLock } from '@tabler/icons-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { toast } from 'sonner'
import { Badge, Button, Card, EmptyState, PageHeader, Select, Skeleton } from '@/components/ui'
import { api, errorMessage } from '@/lib/api'
import type { Duty, DutyAnswer, DutyClosing, UnsaidDuty } from '@/lib/types'
import { cn, formatDay } from '@/lib/utils'
import { dueState, projectsOf } from './duties'

const FIRST = 6 // shown of each part at first
const ALL = '__all'
const SOURCES: Record<string, string> = {
  mail: 'Mail', phone: 'Messages', meeting: 'Meeting', journal: 'Journal', odoo: 'Task list', git: 'Code', github: 'GitHub', claude_code: 'Coding session',
  codex: 'Coding session', joplin: 'Notes', memory: 'Memory', document: 'Document'
}

export function useDuties() {
  return useQuery({ queryKey: ['duties'], queryFn: () => api.duties.list(), refetchInterval: 60_000, staleTime: 15_000 })
}

export function DutiesPage() {
  const all = useDuties()
  const closed = useQuery({ queryKey: ['duties', 'closings'], queryFn: () => api.duties.closings(), staleTime: 15_000 })
  const unsaid = useQuery({ queryKey: ['duties', 'unsaid'], queryFn: () => api.duties.unsaid(), staleTime: 15_000 })
  const [project, setProject] = useState(ALL)
  const projects = projectsOf(all.data ?? [])
  const wanted = projects.includes(project) ? project : ALL // its last one may just have been closed
  const listed = (all.data ?? []).filter((d) => wanted === ALL || d.project === wanted)
  const sure = listed.filter((d) => !d.unsure)
  const unsure = listed.filter((d) => d.unsure)
  const toCheck = (closed.data ?? []).filter((c) => c.right === null && !c.open_again && !c.withdrawn)

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto w-full max-w-[860px] px-4 pb-10 pt-6 sm:px-6">
        <PageHeader className="px-0 pb-0 pt-2" title="Open matters" description="What you still have to do, and what others owe you." />
        {all.isLoading ? (
          <Skeleton className="mt-5 h-24 w-full rounded-xl" />
        ) : all.isError ? (
          <EmptyState icon={<IconChecklist />} title="Couldn't load your open matters" description={errorMessage(all.error)} />
        ) : !all.data?.length && !toCheck.length ? (
          <EmptyState icon={<IconChecklist />} title="Nothing is open" description="Promises, tasks and answers people wait for appear here." />
        ) : (
          <div className="mt-4 space-y-6">
            {projects.length > 1 && (
              <Select
                aria-label="Project"
                value={wanted}
                onValueChange={setProject}
                options={[{ value: ALL, label: 'All projects' }, ...projects.map((p) => ({ value: p, label: p }))]}
              />
            )}
            {toCheck.length > 0 && (
              <Part title="Closed for you" count={toCheck.length} hint="Something you or others wrote showed that these are over. Is that right?">
                {toCheck.map((c) => (
                  <ClosingCard key={c.id} closing={c} />
                ))}
              </Part>
            )}
            {!!unsaid.data?.length && (
              <Part title="What I didn't tell you" count={unsaid.data.length} hint="A few open matters of this week. Should I have told you?">
                {unsaid.data.map((d) => (
                  <UnsaidCard key={d.key} duty={d} />
                ))}
              </Part>
            )}
            <Listed title="Yours to do" duties={sure.filter((d) => d.owner === 'me')} />
            <Listed title="Others owe you" duties={sure.filter((d) => d.owner !== 'me')} />
            {unsure.length > 0 && <Listed title="Not sure about these" duties={unsure} />}
          </div>
        )}
      </div>
    </div>
  )
}

function Listed({ title, duties }: { title: string; duties: Duty[] }) {
  const [more, setMore] = useState(false)
  return (
    <Part title={title} count={duties.length}>
      {duties.length === 0 && <p className="text-sm text-fg-muted">Nothing here.</p>}
      {(more ? duties : duties.slice(0, FIRST)).map((d) => (
        <DutyCard key={d.key} duty={d} />
      ))}
      {duties.length > FIRST && (
        <button type="button" aria-expanded={more} onClick={() => setMore((m) => !m)} className="flex h-10 items-center gap-1 text-xs font-medium text-accent-text">
          <IconChevronDown size={13} className={cn('transition-transform', more && 'rotate-180')} />
          {more ? <span>Show fewer</span> : <span>Show the other {duties.length - FIRST}</span>}
        </button>
      )}
    </Part>
  )
}

function Part({ title, count, hint, children }: { title: string; count: number; hint?: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h2 className="flex items-center gap-2 text-sm font-semibold text-fg">
        <span>{title}</span>
        {count > 0 && (
          <span translate="no" className="text-xs font-normal text-fg-muted">
            {count}
          </span>
        )}
      </h2>
      {hint && <p className="text-xs text-fg-subtle">{hint}</p>}
      {children}
    </section>
  )
}

function Where({ source, project, person, hidden }: { source: string; project: string; person: string; hidden: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-fg-muted">
      {(project || person) && (
        <span translate="no" className="min-w-0 truncate font-medium text-fg">
          {[project, person].filter(Boolean).join(' · ')}
        </span>
      )}
      <Badge tone="neutral">{SOURCES[source] ?? source}</Badge>
      {hidden && <IconLock size={13} className="shrink-0 text-success" title="Only you see this. It never goes to Claude." />}
    </div>
  )
}

const UNSURE: Record<Exclude<Duty['unsure'], ''>, string> = {
  who: "I'm not sure that this side has to do it.",
  answered: 'They wrote about it since, so it may be settled.',
  unchecked: "I haven't checked it against the later mails yet."
}

function DutyCard({ duty }: { duty: Duty }) {
  const queries = useQueryClient()
  const refresh = () => queries.invalidateQueries({ queryKey: ['duties'] })
  const failed = (e: unknown) => toast.error("Couldn't save that", { description: errorMessage(e) })
  const answer = useMutation({
    mutationFn: (said: DutyAnswer) => api.duties.answer(duty.key, said),
    onSuccess: (_, said) => {
      void refresh()
      if (said.state === 'postponed') return void toast.success('You will hear of it again later')
      toast.success(said.state === 'done' ? 'Marked as done' : 'Taken off the list', {
        action: { label: 'Undo', onClick: () => void api.duties.answer(duty.key, { state: 'open' }).then(refresh, failed) }
      })
    },
    onError: failed
  })
  const due = dueState(duty, new Date())
  return (
    <Card className="px-4 py-3">
      <Where source={duty.source} project={duty.project} person={duty.person} hidden={duty.private} />
      <p translate="no" className="selectable mt-1.5 whitespace-pre-wrap break-words text-sm text-fg">
        {duty.text}
      </p>
      <p className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted">
        {due && (
          <span className={cn(due.late && 'font-medium text-danger')}>
            <span>{due.late ? 'Was due on' : 'Due on'}</span> <span translate="no">{formatDay(due.day)}</span>
          </span>
        )}
        <span>
          <span>Open since</span> <span translate="no">{formatDay((duty.since || duty.first_seen).slice(0, 10))}</span>
        </span>
        {duty.postponed_to && (
          <span>
            <span>Put off until</span> <span translate="no">{formatDay(localDay(duty.postponed_to))}</span>
          </span>
        )}
      </p>
      {duty.unsure && <p className="mt-1 text-xs text-fg-subtle">{UNSURE[duty.unsure]}</p>}
      <div className="mt-2.5 flex flex-wrap gap-2">
        <Button size="md" variant="secondary" disabled={answer.isPending} onClick={() => answer.mutate({ state: 'done' })}>
          Done
        </Button>
        <Button size="md" variant="ghost" disabled={answer.isPending} onClick={() => answer.mutate({ state: 'postponed', days: 1 })}>
          Tomorrow
        </Button>
        <Button size="md" variant="ghost" disabled={answer.isPending} onClick={() => answer.mutate({ state: 'postponed', days: 7 })}>
          In a week
        </Button>
        <Button size="md" variant="ghost" disabled={answer.isPending} onClick={() => answer.mutate({ state: 'dropped' })}>
          Not needed
        </Button>
      </div>
    </Card>
  )
}

const WHY_QUIET: Record<UnsaidDuty['reason'], string> = {
  low: "I didn't think it mattered enough.",
  later: 'I wanted to wait for a better day.',
  full: 'Other things came first.'
}

function UnsaidCard({ duty }: { duty: UnsaidDuty }) {
  const queries = useQueryClient()
  const judge = useMutation({
    mutationFn: (should: boolean) => api.duties.judgeSilence(duty.key, should),
    onSuccess: () => queries.invalidateQueries({ queryKey: ['duties'] }),
    onError: (e) => toast.error("Couldn't save that", { description: errorMessage(e) })
  })
  return (
    <Card className="px-4 py-3">
      <Where source={duty.source} project={duty.project} person={duty.person} hidden={duty.private} />
      <p translate="no" className="selectable mt-1.5 whitespace-pre-wrap break-words text-sm text-fg">
        {duty.text}
      </p>
      <p className="mt-1.5 text-xs text-fg-muted">{WHY_QUIET[duty.reason]}</p>
      <div className="mt-2.5 flex flex-wrap gap-2">
        <Button size="md" variant="secondary" disabled={judge.isPending} onClick={() => judge.mutate(true)}>
          Yes, tell me such things
        </Button>
        <Button size="md" variant="ghost" disabled={judge.isPending} onClick={() => judge.mutate(false)}>
          No, rightly quiet
        </Button>
      </div>
    </Card>
  )
}

function localDay(iso: string): string {
  const d = new Date(iso)
  return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`
}

function ClosingCard({ closing }: { closing: DutyClosing }) {
  const queries = useQueryClient()
  const judge = useMutation({
    mutationFn: (right: boolean) => api.duties.judgeClosing(closing.id, right),
    onSuccess: () => queries.invalidateQueries({ queryKey: ['duties'] }),
    onError: (e) => toast.error("Couldn't save that", { description: errorMessage(e) })
  })
  return (
    <Card className="px-4 py-3">
      <Where source={closing.source} project={closing.project} person={closing.person} hidden={closing.private} />
      <p translate="no" className="selectable mt-1.5 whitespace-pre-wrap break-words text-sm text-fg">
        {closing.duty}
      </p>
      {closing.proof && (
        <p className="mt-1.5 text-xs text-fg-muted">
          <span>Because of:</span>{' '}
          <span translate="no" className="selectable break-words">
            {closing.proof}
          </span>
        </p>
      )}
      <div className="mt-2.5 flex flex-wrap gap-2">
        <Button size="md" variant="secondary" disabled={judge.isPending} onClick={() => judge.mutate(true)}>
          Yes, it's over
        </Button>
        <Button size="md" variant="ghost" disabled={judge.isPending} onClick={() => judge.mutate(false)}>
          No, still open
        </Button>
      </div>
    </Card>
  )
}
