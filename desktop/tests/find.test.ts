import assert from 'node:assert/strict'
import { test } from 'node:test'
import { GROUPS, groupsFor, merged } from '../src/features/find/find.ts'
import type { FoundItem } from '../src/lib/types.ts'

const item = (title: string, score: number, at: string) => ({ title, score, at }) as FoundItem

test('late answers find their place among those that are there', () => {
  const quick = [item('a', 0.1, '2026-05-01'), item('b', 0.05, '2026-05-01')]
  assert.deepEqual(merged([quick, undefined]).map((i) => i.title), ['a', 'b'])
  assert.deepEqual(merged([quick, [item('c', 0.1, '2026-05-02'), item('d', 0.07, '')]]).map((i) => i.title), ['c', 'a', 'd', 'b'])
})

test('a chosen source is the only one asked', () => {
  assert.deepEqual(groupsFor('mail'), [['mail']])
  assert.equal(groupsFor(''), GROUPS)
})
