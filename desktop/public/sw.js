// Opens the interface on a phone while the computer can't be reached: what was written waits there (stores/outbox.ts).
// Only the interface's own files are kept. Answers of the engine, and everything under these paths, are never touched.
const CACHE = 'sentient-ui-1'
const SAME = { ignoreVary: true } // a script is asked for with an Origin, the copy was fetched without one
const PRIVATE = /^\/(api|ws|v1|hooks|node)(\/|$)/

const own = (url) => url.origin === self.location.origin && !PRIVATE.test(url.pathname)

/** Keep every file of the version the computer serves now, and drop those of earlier ones. */
async function keep() {
  const answer = await fetch('/files.json', { cache: 'no-store' })
  if (!answer.ok) return
  const names = new Set((await answer.json()).map((n) => `/${n}`))
  const cache = await caches.open(CACHE)
  const page = await fetch('/', { cache: 'no-store' })
  for (const name of names) if (!(await cache.match(name, SAME))) await cache.add(name)
  if (page.ok) await cache.put('/', page) // last: an old page with its old files is better than a new one without
  for (const r of await cache.keys()) {
    const path = new URL(r.url).pathname
    if (path.startsWith('/assets/') && !names.has(path)) await cache.delete(r)
  }
}

self.addEventListener('install', (e) => e.waitUntil(keep().then(() => self.skipWaiting())))

self.addEventListener('activate', (e) =>
  e.waitUntil(
    (async () => {
      for (const name of await caches.keys()) if (name.startsWith('sentient-ui-') && name !== CACHE) await caches.delete(name)
      await self.clients.claim()
    })()
  )
)

self.addEventListener('message', (e) => {
  if (e.data === 'keep') e.waitUntil(keep().catch(() => undefined))
})

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url)
  if (e.request.method !== 'GET' || !own(url)) return
  if (url.pathname.startsWith('/assets/')) {
    // the name changes with the content, so what is kept is always right
    e.respondWith(caches.match(e.request, SAME).then((kept) => kept ?? fetch(e.request)))
    return
  }
  e.respondWith(
    (async () => {
      const cache = await caches.open(CACHE)
      const key = e.request.mode === 'navigate' ? '/' : e.request
      try {
        const fresh = await fetch(e.request, { signal: AbortSignal.timeout(4000) })
        if (fresh.ok && key !== '/') await cache.put(key, fresh.clone())
        return fresh
      } catch (err) {
        const kept = await cache.match(key, SAME)
        if (kept) return kept
        throw err
      }
    })()
  )
})
