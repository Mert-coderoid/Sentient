/** Messages the engine hasn't confirmed yet, kept on this device: a lost connection or a closed app loses none of them.
 *  Each has an id of its own (`op`) that stays the same however often it is sent, so the engine carries it out once. */
import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'

export const LATE_MS = 10 * 60_000 // what waited longer is sent only when the user says so again; the engine holds to it too
export const MOST = 50 // the next one stays in the message box: none of these is dropped for it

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
  /** The browser refused to store them: they wait only for as long as this page is open. */
  unsaved: boolean
  /** False when there is no room: the message isn't kept, so whoever asked has to keep it. */
  add: (item: Waiting) => boolean
  settle: (op: string | null | undefined) => void
}

export const useOutbox = create<OutboxState>()(
  persist(
    (set, get) => ({
      items: [],
      unsaved: false,
      add: (item) => {
        if (!hasRoom(item.op)) return false
        set({ items: [...get().items.filter((i) => i.op !== item.op), item] })
        return true
      },
      settle: (op) => {
        if (op && get().items.some((i) => i.op === op)) set({ items: get().items.filter((i) => i.op !== op) })
      }
    }),
    {
      name: 'sentient.outbox',
      partialize: (s) => ({ items: s.items }),
      storage: createJSONStorage(() => ({
        getItem: (name) => localStorage.getItem(name),
        removeItem: (name) => localStorage.removeItem(name),
        setItem: (name, value) => {
          let unsaved = false
          try {
            localStorage.setItem(name, value)
          } catch {
            unsaved = true // storage is full or switched off
          }
          queueMicrotask(() => {
            if (useOutbox.getState().unsaved !== unsaved) useOutbox.setState({ unsaved })
          })
        }
      }))
    }
  )
)

/** Whether one more message could wait here; one that waits already always can. */
export function hasRoom(op?: string): boolean {
  const { items } = useOutbox.getState()
  return items.length < MOST || items.some((i) => i.op === op)
}

export function isLate(item: Waiting, now = Date.now()): boolean {
  return now - item.at > LATE_MS
}
