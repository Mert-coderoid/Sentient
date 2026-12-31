/** Shows the interface in another language without touching where its texts are written: they stay English in the code,
 *  and a dictionary (`tr.json`) says how they read. A text that isn't in it stays English. */

type Dictionary = Record<string, string>
type Pattern = { match: RegExp; to: string; letters: number; named: boolean }

let exact = new Map<string, string>()
let patterns: Pattern[] = []
let known = new Map<string, string>()

const squeeze = (s: string) => s.replace(/\s+/g, ' ').trim()

/** `{}` in an English text is any value and `{#}` one that starts with a digit ("Sunday at {#}"); its translation names them `{1}`, `{2}`, … or repeats `{}` in order. */
export function setDictionary(entries: Dictionary): void {
  exact = new Map()
  patterns = []
  known = new Map()
  for (const [from, to] of Object.entries(entries)) {
    if (!/\{#?\}/.test(from)) exact.set(from, to)
    else {
      const parts = from.split(/(\{#?\})/).map((p) => (p === '{}' ? '(.*?)' : p === '{#}' ? '(\\d.*?)' : p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
      patterns.push({ match: new RegExp(`^${parts.join('')}$`, 's'), to, letters: from.replace(/[^A-Za-z]/g, '').length, named: /^[A-Z].*: \{\}$/.test(from) })
    }
  }
  patterns.sort((a, b) => b.letters - a.letters)
}

/** Short patterns ("{} runs", "{} at {}") would fit sentences people wrote as well: they take only a short text
 *  with a digit, unless they start like a heading ("Suggested: {}"). */
const SHORT = 8
const SHORT_TEXT = 32

export function translate(text: string): string {
  if (!exact.size || !/[A-Za-z]{2}/.test(text)) return text
  const done = known.get(text)
  if (done !== undefined) return done
  const said = text.match(/^\s*/)![0] + inner(squeeze(text)) + text.trimStart().match(/\s*$/)![0]
  if (known.size > 4000) known.clear()
  known.set(text, said)
  return said
}

function inner(text: string): string {
  const whole = exact.get(text)
  if (whole !== undefined) return whole
  if (text.length > 400 || text.includes('[')) return text
  for (const p of patterns) {
    if (p.letters < SHORT && !p.named && (text.length > SHORT_TEXT || !/\d/.test(text))) continue
    const m = p.match.exec(text)
    if (!m) continue
    const values = m.slice(1).map((v) => exact.get(v) ?? v)
    let next = 0
    return p.to.replace(/\{(\d*)\}/g, (_, n: string) => values[n ? Number(n) - 1 : next++] ?? '')
  }
  return text
}

// ---------------------------------------------------------------- what the JSX runtime asks
/** Shown as they are: code, commands and what an approval would send. */
const EXACT = new Set<unknown>(['pre', 'code', 'textarea', 'dd'])
const SHOWN = ['title', 'placeholder', 'aria-label', 'alt', 'aria-description', 'aria-roledescription']

/** Handed through libraries that render without this runtime. */
const PASSED_ON = ['aria-label', 'placeholder']

/** The props with their texts translated. `translate="no"` leaves an element's own text alone: what people wrote. */
export function translated<P>(type: unknown, props: P): P {
  if (!exact.size || !props) return props
  const given = props as Record<string, unknown>
  let out: Record<string, unknown> | null = null
  for (const name of typeof type === 'string' ? SHOWN : PASSED_ON) {
    const text = given[name]
    if (typeof text !== 'string') continue
    const said = translate(text)
    if (said !== text) (out ??= { ...given })[name] = said
  }
  if (given.translate !== 'no' && !EXACT.has(type)) {
    const said = children(given.children)
    if (said !== given.children) (out ??= { ...given }).children = said
  }
  return (out ?? props) as P
}

const plain = (c: unknown) => typeof c === 'string' || typeof c === 'number' || c === null || c === undefined || typeof c === 'boolean'

function children(given: unknown): unknown {
  if (typeof given === 'string') return translate(given)
  if (!Array.isArray(given) || !given.some((c) => typeof c === 'string')) return given
  if (given.every(plain)) {
    // "{n} tasks" arrives in pieces, and another language puts them in another order
    const whole = given.filter((c) => typeof c === 'string' || typeof c === 'number').join('')
    const said = translate(whole)
    if (said !== whole) return said
  }
  return given.map((c) => (typeof c === 'string' ? translate(c) : c))
}
