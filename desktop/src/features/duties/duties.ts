import type { Duty } from '@/lib/types'

/** The day something is due and whether that day is over. The last hour of the day itself is still in time. */
export function dueState(duty: Pick<Duty, 'due_at'>, now: Date): { day: string; late: boolean } | null {
  const day = duty.due_at?.slice(0, 10)
  if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return null
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
  return { day, late: day < today }
}

export function projectsOf(duties: Array<Pick<Duty, 'project'>>): string[] {
  return [...new Set(duties.map((d) => d.project).filter(Boolean))].sort((a, b) => a.localeCompare(b))
}
