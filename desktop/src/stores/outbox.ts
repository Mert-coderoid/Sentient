/** Messages the engine hasn't confirmed yet, kept on this device: a lost connection or a closed app loses none of them.
 *  Each has an id of its own (`op`) that stays the same however often it is sent, so the engine carries it out once. */
import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'

export const LATE_MS = 10 * 60_000 // what waited longer is sent only when the user says so again; the engine holds to it too
const MOST = 50

export interface Waiting {
  op: string
  sessionId: string | null
  text: string
  /** Names of files that are on the computer already. */
  attachments: string[]
  model?: string
  at: number
}

interface OutboxState {
  items: Waiting[]
  add: (item: Waiting) => void
  settle: (op: string | null | undefined) => void
}

export const useOutbox = create<OutboxState>()(
  persist(
    (set, get) => ({
      items: [],
      add: (item) => set({ items: [...get().items.filter((i) => i.op !== item.op), item].slice(-MOST) }),
      settle: (op) => {
        if (op && get().items.some((i) => i.op === op)) set({ items: get().items.filter((i) => i.op !== op) })
      }
    }),
    { name: 'sentient.outbox', storage: createJSONStorage(() => localStorage) }
  )
)

export function isLate(item: Waiting, now = Date.now()): boolean {
  return now - item.at > LATE_MS
}
