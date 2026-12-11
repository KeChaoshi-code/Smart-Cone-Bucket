import test from 'node:test'
import assert from 'node:assert/strict'
import { alarmActions } from '../src/services/history.ts'

test('alarm actions separate knowledge, actual recovery and terminal closure', () => {
  assert.deepEqual(alarmActions('open'), ['acknowledge', 'resolve'])
  assert.deepEqual(alarmActions('acknowledged'), ['resolve'])
  assert.deepEqual(alarmActions('resolved'), ['close'])
  assert.deepEqual(alarmActions('closed'), [])
})

test('alarm broadcasts reject older revisions and logout clears alarm evidence', async () => {
  const auth = await import('../src/services/auth.ts')
  const { data, applyRealtime } = await import('../src/services/data.ts')
  const { nextTick } = await import('../node_modules/vue/index.js')
  const original = globalThis.fetch
  globalThis.fetch = async () => new Response('[]')
  try {
    auth.setSession('fixture-alarm-session', 3600, { id: 1, username: 'fixture', role: 'viewer' })
    await nextTick()
    for (let i = 0; data.loading && i < 200; i++) await new Promise(resolve => setTimeout(resolve, 1))
    applyRealtime({ type: 'alarm_updated', timestamp: '2026-10-13T00:00:03Z', data: { alarm: { id: 12, revision: 3, status: 'resolved', updated_at: '2026-10-13T00:00:03Z' } } })
    applyRealtime({ type: 'alarm_created', timestamp: '2026-10-13T00:00:04Z', data: { alarm: { id: 12, revision: 1, status: 'open', updated_at: '2026-10-13T00:00:01Z' } } })
    assert.equal(data.alarms[0].status, 'resolved'); assert.equal(data.alarms[0].revision, 3)
    auth.clearSession(); await nextTick(); assert.equal(data.alarms.length, 0)
  } finally { auth.clearSession(); await nextTick(); globalThis.fetch = original }
})

test('operation audit route requires administrator while alarm reads allow viewers', async () => {
  const auth = await import('../src/services/auth.ts')
  const { navigate, route } = await import('../src/router.ts')
  const { nextTick } = await import('../node_modules/vue/index.js')
  const original = globalThis.fetch
  globalThis.fetch = async () => new Response('[]')
  try {
    auth.setSession('fixture-viewer', 3600, { id: 1, username: 'fixture', role: 'viewer' }); await nextTick()
    navigate('/operation-logs'); assert.equal(route.value, '/dashboard')
    navigate('/alarms'); assert.equal(route.value, '/alarms')
    auth.setSession('fixture-admin', 3600, { id: 2, username: 'fixture', role: 'admin' }); await nextTick()
    navigate('/operation-logs'); assert.equal(route.value, '/operation-logs')
  } finally { auth.clearSession(); await nextTick(); globalThis.fetch = original }
})
