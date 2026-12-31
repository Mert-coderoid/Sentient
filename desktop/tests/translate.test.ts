import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { setDictionary, translate, translated } from '../src/i18n/translate.ts'

const DICTIONARY = { Tasks: 'Görevler', '{} task{}': '{1} görev', 'Retry of #{}': '{}. çalışmanın yeniden denemesi', '“{}” to {}': '{2} için “{1}”', running: 'çalışıyor', 'Now {}': 'Şimdi {}' }

test('texts are found whatever their spaces, and what is unknown stays', () => {
  setDictionary(DICTIONARY)
  assert.equal(translate('Tasks'), 'Görevler')
  assert.equal(translate(' Tasks\n'), ' Görevler\n')
  assert.equal(translate('Something new'), 'Something new')
  assert.equal(translate('5 tasks'), '5 görev')
  assert.equal(translate('“a” to b'), '“a” to b') // too short to be sure without a number
  assert.equal(translate('Now running'), 'Now running')
})

test('a sentence somebody wrote is not taken for a pattern', () => {
  setDictionary(DICTIONARY)
  assert.equal(translate('please finish all my tasks'), 'please finish all my tasks')
  assert.equal(translate('Maya has a call with the team tomorrow, 3 of her tasks'), 'Maya has a call with the team tomorrow, 3 of her tasks')
})

test('pieces of one text are read together', () => {
  setDictionary(DICTIONARY)
  assert.deepEqual(translated('span', { children: [3, ' task', 's'] }), { children: '3 görev' })
  assert.deepEqual(translated('button', { 'aria-label': 'Tasks', children: 'x' }), { 'aria-label': 'Görevler', children: 'x' })
})

test('code, approvals and marked elements are shown as they are', () => {
  setDictionary(DICTIONARY)
  for (const type of ['pre', 'code', 'dd', 'textarea']) assert.deepEqual(translated(type, { children: 'Tasks' }), { children: 'Tasks' })
  assert.deepEqual(translated('div', { translate: 'no', children: 'Tasks' }), { translate: 'no', children: 'Tasks' })
})

test('without a dictionary nothing is touched', () => {
  setDictionary({})
  const props = { children: 'Tasks' }
  assert.equal(translated('div', props), props)
})

test('every value a translation names is in its English text', () => {
  const tr = JSON.parse(readFileSync(new URL('../src/i18n/tr.json', import.meta.url), 'utf8')) as Record<string, string>
  for (const [from, to] of Object.entries(tr)) {
    const values = from.split(/\{#?\}/).length - 1
    const named = [...to.matchAll(/\{(\d*)\}/g)]
    assert.ok(named.every((m, i) => (m[1] ? Number(m[1]) : i + 1) <= values), from)
    assert.ok(to.trim(), from)
  }
})

test('a time needs a digit, and repeat times read whole', () => {
  setDictionary(JSON.parse(readFileSync(new URL('../src/i18n/tr.json', import.meta.url), 'utf8')))
  assert.equal(translate('Every day at 21:00'), 'Her gün 21:00')
  assert.equal(translate('Every Monday ve Thursday at 9:00'), 'Her pazartesi ve perşembe 9:00')
  assert.equal(translate('Every Monday, Wednesday ve Friday at 9:00'), 'Her pazartesi, çarşamba ve cuma 9:00')
  assert.equal(translate('Sunday at 18:30'), 'pazar 18:30')
  assert.equal(translate('Sunday at the lake with Anika'), 'Sunday at the lake with Anika')
  assert.equal(translate('Every client gets a call'), 'Every client gets a call')
})

test('the ready-made questions are sent in the language of the window', () => {
  const words = JSON.parse(readFileSync(new URL('../src/i18n/tr.json', import.meta.url), 'utf8')) as Record<string, string>
  for (const [file, name] of [['chat/EmptyChat.tsx', 'SUGGESTIONS'], ['tasks/TasksPage.tsx', 'STARTERS']]) {
    const source = readFileSync(new URL(`../src/features/${file}`, import.meta.url), 'utf8')
    const list = source.slice(source.indexOf(`const ${name}`))
    const prompts = [...list.slice(0, list.indexOf('\n]')).matchAll(/prompt: (['"])(.*?)\1(?=,?\s)/g)].map((m) => m[2].trim())
    assert.ok(prompts.length >= 4, file)
    for (const p of prompts) assert.ok(words[p], `${file}: ${p}`)
    assert.match(source, /translate\(s\.prompt\)/)
  }
})
