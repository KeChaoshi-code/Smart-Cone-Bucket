import test from 'node:test'
import assert from 'node:assert/strict'
import { taskActions, taskLabels } from '../src/services/triangle.ts'
test('Web only requests task operations; device confirmation states stay read-only', () => {
  assert.deepEqual(taskActions('created'), ['start','abort'])
  assert.deepEqual(taskActions('deployed'), ['request-return'])
  assert.deepEqual(taskActions('paused'), ['request-return'])
  for (const state of ['deploying','return_requested','returning','completed','failed','rejected','aborted']) assert.deepEqual(taskActions(state), [])
  assert.equal(Object.keys(taskLabels).length,11)
})

import { markerKey } from '../src/map/marker-key.ts'
test('event, task target, actual and device points with equal IDs never collide', () => {
  const keys = ['event','task_target','task_actual','triangle'].map(kind => markerKey({ id:7,kind }))
  assert.equal(new Set(keys).size,4)
  assert.equal(markerKey({id:7,kind:'triangle'}),markerKey({id:7,kind:'master_cone'}))
})
import { markerOffsets } from '../src/map/marker-key.ts'
test('co-located event/target/actual/device markers have separate display offsets while coordinates stay unchanged', () => {
  const markers=['event','task_target','task_actual','triangle'].map(kind=>({id:1,kind,position:[116.4,39.9]}))
  const before=JSON.stringify(markers)
  const offsets=markerOffsets(markers)
  assert.equal(new Set([...offsets.values()].map(value=>JSON.stringify(value))).size,4)
  assert.equal(JSON.stringify(markers),before)
  assert.deepEqual(markerOffsets([markers[0]]).get('event-1'),[0,0])
})
