import type { FoundItem, FoundSource } from '@/lib/types'

/** Asked apart: reading every session and every mail takes seconds, the rest answers at once. */
export const GROUPS: FoundSource[][] = [['file', 'memory', 'duty', 'event', 'calendar', 'chat', 'meeting', 'phone', 'document', 'note', 'task'], ['session', 'commit'], ['mail'], ['photo']]

/** The answers that are there so far as one list, best first; of two equally good ones the newer. */
export function merged(lists: Array<FoundItem[] | undefined>): FoundItem[] {
  return lists.flatMap((l) => l ?? []).sort((a, b) => (b.score ?? 0) - (a.score ?? 0) || b.at.localeCompare(a.at))
}

/** The groups that hold one of the chosen sources; all of them when none is chosen. */
export function groupsFor(chosen: string): FoundSource[][] {
  return chosen ? [[chosen as FoundSource]] : GROUPS
}
