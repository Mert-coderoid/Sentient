/** The user's own files by what they are. A list of moves is carried out from here only after a press. */
import { IconFileText, IconFolder, IconSearch } from '@tabler/icons-react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { toast } from 'sonner'
import { Badge, Button, Card, EmptyState, Input, PageHeader, Select, Skeleton } from '@/components/ui'
import { api, errorMessage } from '@/lib/api'
import type { DocumentOverview, FilePlan, KnownDocument } from '@/lib/types'
import { formatBytes, formatDateTime, formatDay } from '@/lib/utils'
import { openDocument } from './open'

const ALL = '__all'
export const DOCUMENT_TYPES: Record<string, string> = {
  invoice: 'Bill', warranty: 'Warranty', contract: 'Contract', letter: 'Letter', official: 'Official letter', reminder: 'Payment reminder', cancellation: 'Cancellation',
  offer: 'Offer', order: 'Order', delivery_note: 'Delivery note', insurance: 'Insurance', tax: 'Tax document', payslip: 'Payslip', statement: 'Account statement',
  ticket: 'Ticket', medical: 'Medical document', certificate: 'Certificate', cv: 'CV', manual: 'Manual', other: 'Other document'
}

export function useDocuments() {
  return useQuery({ queryKey: ['documents'], queryFn: () => api.documents.overview(), staleTime: 60_000 })
}

export function DocumentsPage() {
  const told = useDocuments()
  const [text, setText] = useState('')
  const [words, setWords] = useState('')
  const [type, setType] = useState(ALL)
  const [copies, setCopies] = useState(false)
  const found = useQuery({
    queryKey: ['documents', 'list', words, type, copies],
    queryFn: () => api.documents.list({ words, type: type === ALL ? '' : type, copies }),
    enabled: !!told.data?.enabled,
    placeholderData: keepPreviousData
  })
  const d = told.data
  const waiting = (d?.plans ?? []).filter((p) => p.state === 'planned' || p.state === 'done')

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto w-full max-w-[860px] px-4 pb-10 pt-6 sm:px-6">
        <PageHeader className="px-0 pb-0 pt-2" title="Documents" description="Your bills, contracts, warranties and letters. Files stay where they are." />
        {told.isLoading ? (
          <Skeleton className="mt-5 h-24 w-full rounded-xl" />
        ) : told.isError ? (
          <EmptyState icon={<IconFolder />} title="Couldn't load your documents" description={errorMessage(told.error)} />
        ) : !d?.enabled ? (
          <EmptyState icon={<IconFolder />} title="Documents are turned off" description="Name the folders with your documents in the settings." />
        ) : (
          <>
            {waiting.length > 0 && (
              <Part title="Tidying up">
                {waiting.map((p) => (
                  <PlanCard key={p.plan} plan={p} />
                ))}
              </Part>
            )}
            <Elsewhere elsewhere={d.elsewhere ?? {}} archive={d.archive} />
            {d.suggestions.length > 0 && (
              <Part title="Do these belong together?">
                {d.suggestions.slice(0, 5).map((s) => (
                  <LinkCard key={s.link} link={s.link} a={s.a_name} b={s.b_name} />
                ))}
              </Part>
            )}
            <form
              className="mt-5 flex flex-col gap-2 sm:flex-row"
              onSubmit={(e) => {
                e.preventDefault()
                setWords(text.trim())
              }}
            >
              <Input
                size="lg"
                type="search"
                enterKeyHint="search"
                aria-label="Search your documents"
                placeholder="Phone bill"
                leftIcon={<IconSearch />}
                value={text}
                onChange={(e) => {
                  setText(e.target.value)
                  if (!e.target.value) setWords('')
                }}
              />
              <div className="flex gap-2">
                <Select
                  aria-label="Kind of document"
                  className="h-10 min-w-0 flex-1 sm:w-48"
                  value={type}
                  onValueChange={setType}
                  options={[{ value: ALL, label: 'Every kind' }, ...Object.keys(d.types).map((t) => ({ value: t, label: `${DOCUMENT_TYPES[t] ?? t}` }))]}
                />
                <Button type="submit" className="h-10" disabled={!text.trim()}>
                  Search
                </Button>
              </div>
            </form>
            {d.copies.n > 0 && (
              <Button variant="ghost" size="sm" className="mt-2" aria-pressed={copies} onClick={() => setCopies(!copies)}>
                {copies ? 'Show all documents' : 'Show only files that lie in several places'}
              </Button>
            )}
            {found.isError ? (
              <EmptyState icon={<IconFileText />} title="The search failed" description={errorMessage(found.error)} />
            ) : found.data && !found.data.documents.length ? (
              <EmptyState icon={<IconFileText />} title="Nothing found" description="Try other words, or another kind." />
            ) : (
              <ul className="mt-3 space-y-2">
                {(found.data?.documents ?? []).map((one) => (
                  <li key={one.id}>
                    <DocumentCard one={one} />
                  </li>
                ))}
              </ul>
            )}
            {!!found.data && found.data.of > found.data.documents.length && (
              <p className="mt-3 text-xs text-fg-subtle">
                {found.data.documents.length} of {found.data.of} documents are shown.
              </p>
            )}
          </>
        )}
      </div>
    </div>
  )
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-5">
      <h2 className="mb-2 text-sm font-medium text-fg">{title}</h2>
      <div className="space-y-2">{children}</div>
    </section>
  )
}

function Elsewhere({ elsewhere, archive }: Pick<DocumentOverview, 'elsewhere' | 'archive'>) {
  const sources = Object.entries(elsewhere)
  if (!sources.length && !archive?.on && !archive?.ready) return null
  return (
    <Part title="On your phone and in Google Drive">
      {sources.map(([source, now]) => (
        <Card key={source} className="space-y-0.5 p-3 text-xs text-fg-muted">
          <span className="block text-sm font-medium text-fg">{source === 'phone' ? 'Phone' : 'Google Drive'}</span>
          <span className="block">{now.files_known} files are known. They stay there.</span>
          {!!now.waiting && <span className="block">{now.waiting} files there weren't read yet.</span>}
          <span className="block">{now.seen_at ? <>Last seen {formatDateTime(now.seen_at)}</> : 'Never seen yet.'}</span>
          {now.why && <span className="block">{now.why}</span>}
        </Card>
      ))}
      {(archive?.on || archive?.ready > 0) && (
        <Card className="space-y-0.5 p-3 text-xs text-fg-muted">
          <span className="block text-sm font-medium text-fg">Archive in Google Drive</span>
          <span className="block">{archive.on ? 'New files that your rules allow are copied there.' : 'Turned off. Nothing is copied.'}</span>
          <span className="block">{archive.sent} files were copied.</span>
          {archive.ready > 0 && (
            <span className="block">
              {archive.ready} files would go, {formatBytes(archive.bytes)}
            </span>
          )}
        </Card>
      )}
    </Part>
  )
}

function DocumentCard({ one }: { one: KnownDocument }) {
  const about = [one.sender, one.product, one.amount].filter(Boolean).join(' · ')
  return (
    <button type="button" className="w-full text-left" onClick={() => void openDocument(one.id, one.name)}>
      <Card className="p-3 transition-colors hover:border-border-strong">
        <span className="flex flex-wrap items-center gap-2 text-2xs text-fg-subtle">
          <Badge>{DOCUMENT_TYPES[one.type ?? 'other'] ?? 'Other document'}</Badge>
          {one.day && <span>{formatDay(one.day)}</span>}
          {one.path.startsWith('phone:') && <Badge>On the phone</Badge>}
          {one.path.startsWith('drive:') && <Badge>In Google Drive</Badge>}
          {one.places > 1 && <span>{one.places} copies</span>}
        </span>
        <span className="mt-1 block break-words text-sm font-medium text-fg" translate="no">
          {one.name}
        </span>
        {about && (
          <span className="block break-words text-xs text-fg-muted" translate="no">
            {about}
          </span>
        )}
        {one.deadline && <span className="block text-xs text-fg-muted">To be done by {formatDay(one.deadline)}</span>}
        {one.warranty_until && <span className="block text-xs text-fg-muted">Warranty until {formatDay(one.warranty_until)}</span>}
      </Card>
    </button>
  )
}

function PlanCard({ plan }: { plan: FilePlan }) {
  const client = useQueryClient()
  const act = useMutation({
    mutationFn: (what: 'carry-out' | 'take-back' | 'drop') => api.documents.plan(plan.plan, what),
    onSuccess: (r) => {
      if (r.failed) toast.warning(`${r.failed} files could not be moved`, { description: 'The list says why.' })
    },
    onError: (e) => toast.error("That didn't work", { description: errorMessage(e) }),
    onSettled: () => client.invalidateQueries({ queryKey: ['documents'] })
  })
  const planned = plan.state === 'planned'
  return (
    <Card className="p-3">
      <p className="text-sm font-medium text-fg" translate="no">
        {plan.title}
      </p>
      <p className="text-xs text-fg-muted">{planned ? `${plan.files} files would move or get a new name. Nothing has changed yet.` : `${plan.files - plan.failed} files were moved or renamed.`}</p>
      <details className="mt-1 text-xs text-fg-muted">
        <summary className="cursor-pointer py-1">Show the files</summary>
        <ul className="space-y-1.5 break-words" translate="no">
          {plan.moves.map((m) => (
            <li key={m.from}>
              {m.from}
              <br />→ {m.to}
              {m.error && <span className="block text-danger">{m.error}</span>}
            </li>
          ))}
        </ul>
        {plan.files > plan.moves.length && <p className="mt-1">{plan.files - plan.moves.length} more files</p>}
      </details>
      <div className="mt-2 flex gap-2">
        {planned ? (
          <>
            <Button size="sm" loading={act.isPending} onClick={() => act.mutate('carry-out')}>
              Move these files
            </Button>
            <Button size="sm" variant="ghost" disabled={act.isPending} onClick={() => act.mutate('drop')}>
              Leave them
            </Button>
          </>
        ) : (
          <Button size="sm" variant="secondary" loading={act.isPending} onClick={() => act.mutate('take-back')}>
            Put them back
          </Button>
        )}
      </div>
    </Card>
  )
}

function LinkCard({ link, a, b }: { link: number; a: string; b: string }) {
  const client = useQueryClient()
  const act = useMutation({
    mutationFn: (what: 'agree' | 'untie') => api.documents.link(link, what),
    onError: (e) => toast.error("That didn't work", { description: errorMessage(e) }),
    onSettled: () => client.invalidateQueries({ queryKey: ['documents'] })
  })
  return (
    <Card className="flex flex-wrap items-center justify-between gap-2 p-3">
      <span className="min-w-0 break-words text-sm text-fg" translate="no">
        {a} ↔ {b}
      </span>
      <span className="flex gap-2">
        <Button size="sm" variant="secondary" disabled={act.isPending} onClick={() => act.mutate('agree')}>
          They belong together
        </Button>
        <Button size="sm" variant="ghost" disabled={act.isPending} onClick={() => act.mutate('untie')}>
          They don't
        </Button>
      </span>
    </Card>
  )
}
