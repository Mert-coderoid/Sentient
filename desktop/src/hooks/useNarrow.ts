import { useSyncExternalStore } from 'react'

/** Same width as `styles/phone.css`: below it the sidebar no longer fits next to a page. */
const query = typeof window === 'undefined' ? null : window.matchMedia('(max-width: 767px)')
const touch = typeof window === 'undefined' ? null : window.matchMedia('(pointer: coarse)')

const watch = (list: MediaQueryList | null) => (onChange: () => void) => {
  list?.addEventListener('change', onChange)
  return () => list?.removeEventListener('change', onChange)
}

/** The window is as narrow as a phone. */
export const useNarrow = () => useSyncExternalStore(watch(query), () => query?.matches ?? false)

/** The main pointer is a finger: Enter belongs to the on-screen keyboard. */
export const useTouch = () => useSyncExternalStore(watch(touch), () => touch?.matches ?? false)
