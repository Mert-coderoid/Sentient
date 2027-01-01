// A message written while the computer can't be reached waits on the device and is carried out once. Run with `npm test`.
import assert from 'node:assert/strict'
import { after, beforeEach, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const kept = new Map<string, string>()
Object.assign(globalThis, {
  localStorage: { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => kept.set(k, v), removeItem: (k: string) => kept.delete(k) }
})
const vite = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  configFile: false,
  resolve: { alias: { '@': fileURLToPath(new URL('../src', import.meta.url)) } },
  esbuild: { jsx: 'automatic' },
  optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, ws: false, watch: null },
  appType: 'custom',
  logLevel: 'error'
})
after(() => vite.close())
const { useChat } = await vite.ssrLoadModule('/src/stores/chat.ts')
const { useOutbox, LATE_MS, MOST } = await vite.ssrLoadModule('/src/stores/outbox.ts')
const { draftOf } = await vite.ssrLoadModule('/src/features/chat/drafts.ts')
const { live } = await vite.ssrLoadModule('/src/lib/ws.ts')
const { api, ApiError } = await vite.ssrLoadModule('/src/lib/api.ts')

let sent: Array<Record<string, unknown>> = []
let open = false
Object.defineProperty(live, 'isOpen', { get: () => open })
live.waitOpen = async () => open
live.send = (m: Record<string, unknown>) => open && !!sent.push(m)
api.sessions.messages = async () => []
const settled = () => new Promise((r) => setTimeout(r, 20))
const waiting = () => useOutbox.getState().items as Array<{ op: string; text: string; at: number; sessionId: string | null }>

beforeEach(() => {
  sent = []
  open = false
  useChat.setState({ live: {}, resolved: {}, incognito: {} })
  useOutbox.setState({ items: [] })
  api.chat.stream = async function* () {
    throw new ApiError(0, "Can't reach the Sentient engine.", null, '/api/chat')
  }
})

test('what is written out of reach waits on the device and goes out with the same id', async () => {
  await useChat.getState().send('chat', { text: 'Write a.txt' })
  await settled()
  const [item] = waiting()
  assert.equal(item.text, 'Write a.txt')
  assert.ok(kept.get('sentient.outbox')?.includes(item.op)) // also after the app was closed
  assert.deepEqual(useChat.getState().live, {})
  open = true
  await useChat.getState().reconnected()
  assert.deepEqual(sent.map((m) => [m.type, m.op, m.session_id]), [['chat.send', item.op, 'chat']])
  assert.equal(waiting().length, 1) // until the engine has it
  useChat.getState().handleEvent({ type: 'session', session_id: 'chat', op: item.op, client_id: 'x' })
  assert.equal(waiting().length, 0)
})

test('what waited for long goes only when the user says so again', async () => {
  useOutbox.getState().add({ op: 'old', sessionId: null, text: 'Pay it', attachments: [], at: Date.now() - LATE_MS - 1000 })
  open = true
  await useChat.getState().reconnected()
  assert.equal(sent.length, 0)
  await useChat.getState().sendWaiting('old', true)
  assert.equal(sent[0].confirmed, true)
  assert.ok((sent[0].waited_s as number) > LATE_MS / 1000)
})

test('a connection lost on the way asks first, and sends again only what never arrived', async () => {
  open = true
  await useChat.getState().send('chat', { text: 'Write a.txt' })
  const op = sent[0].op
  sent = []
  await useChat.getState().reconnected()
  assert.deepEqual(sent, [{ type: 'send.status', ops: [op] }])
  sent = []
  useChat.getState().handleEvent({ type: 'send_known', op, state: 'unknown', session_id: null })
  await settled()
  assert.deepEqual(sent.map((m) => [m.type, m.op]), [['chat.send', op]])
  sent = []
  useChat.getState().handleEvent({ type: 'send_known', op, state: 'done', session_id: 'chat' })
  await settled()
  assert.equal(sent.length + waiting().length, 0)
  assert.ok(!useChat.getState().live.chat?.streaming)
})

test('trying again after a known failure is a new wish; without an answer it is the same one', async () => {
  open = true
  await useChat.getState().send('chat', { text: 'Write a.txt' })
  const op = sent[0].op
  await useChat.getState().retry('chat')
  assert.equal(sent[1].op, op)
  for (const e of [{ type: 'error', message: 'x', recoverable: false }, { type: 'done', content: '', message_id: null }]) useChat.getState().handleEvent({ ...e, session_id: 'chat', turn_id: 't' })
  await settled()
  await useChat.getState().retry('chat')
  assert.notEqual(sent[2].op, op)
})

test('an incognito message never waits on the device', async () => {
  await useChat.getState().send(null, { text: 'secret', incognito: true })
  await settled()
  assert.equal(waiting().length, 0)
})

const waits = (n: number, at = Date.now()) => ({ op: `w${n}`, sessionId: 'chat', text: `No ${n}`, attachments: [], at })

test('a full queue drops nothing: the next message stays in the box', async () => {
  for (let n = 0; n < MOST; n++) assert.equal(useOutbox.getState().add(waits(n)), true)
  assert.equal(useOutbox.getState().add(waits(MOST)), false)
  assert.equal(useOutbox.getState().add({ ...waits(3), text: 'again' }), true) // the same one once more
  await useChat.getState().send('chat', { text: 'one too many' })
  await settled()
  assert.equal(waiting().length, MOST)
  assert.ok(waiting().some((i) => i.text === 'No 0') && !waiting().some((i) => i.text === 'one too many'))
  assert.equal(draftOf('chat'), 'one too many')
  assert.deepEqual(useChat.getState().live, {})
  useOutbox.getState().settle('w0')
  await useChat.getState().send('chat', { text: 'now it fits' })
  await settled()
  assert.equal(waiting().at(-1)!.text, 'now it fits')
})

test('all that waited goes out after a long break, oldest first', async () => {
  for (let n = 0; n < MOST; n++) useOutbox.getState().add({ ...waits(n), sessionId: `chat${n}` })
  open = true
  await useChat.getState().reconnected()
  assert.deepEqual(sent.map((m) => m.op), waiting().map((i) => i.op))
  assert.equal(sent.length, MOST)
})

test('a browser that stores nothing is said, and the message still waits while the page is open', async () => {
  const store = localStorage.setItem
  localStorage.setItem = () => {
    throw new Error('QuotaExceededError')
  }
  await useChat.getState().send('chat', { text: 'Write a.txt' })
  await settled()
  assert.deepEqual([waiting().length, useOutbox.getState().unsaved], [1, true])
  localStorage.setItem = store
  useOutbox.getState().settle(waiting()[0].op)
  await settled()
  assert.equal(useOutbox.getState().unsaved, false)
})

test('an approval that never arrived can be given again', async () => {
  useChat.setState({ live: { chat: { key: 'chat', sessionId: 'chat', turn: { approvals: [{ approvalId: 'a', status: 'pending' }] }, request: {} } } })
  api.approvals.respond = async () => {
    throw new ApiError(0, "Can't reach the Sentient engine.", null, '/api/approvals')
  }
  await useChat.getState().respondApproval('chat', 'a', 'approved')
  assert.equal(useChat.getState().live.chat.turn.approvals[0].status, 'pending')
})
