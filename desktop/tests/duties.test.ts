import assert from 'node:assert/strict'
import { test } from 'node:test'
import { dueState, projectsOf } from '../src/features/duties/duties.ts'

const now = new Date(2026, 4, 10, 23, 30)

test('something is late only once its day is over', () => {
  assert.deepEqual(dueState({ due_at: '2026-05-10' }, now), { day: '2026-05-10', late: false })
  assert.deepEqual(dueState({ due_at: '2026-05-09T10:00:00+00:00' }, now), { day: '2026-05-09', late: true })
  assert.equal(dueState({ due_at: null }, now), null)
  assert.equal(dueState({ due_at: 'soon' }, now), null)
})

test('each project is offered once, and none for what belongs to no project', () => {
  assert.deepEqual(projectsOf([{ project: 'shop' }, { project: '' }, { project: 'garden' }, { project: 'shop' }]), ['garden', 'shop'])
})
