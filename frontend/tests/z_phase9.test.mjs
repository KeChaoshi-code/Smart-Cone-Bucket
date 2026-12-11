import test from 'node:test'
import assert from 'node:assert/strict'
import { detailRoute } from '../src/services/detail-route.ts'
import { trackGeometry, trackTimeQuery } from '../src/services/track-layer.ts'
test('detail routes recognize only supported resources and safe positive IDs',()=>{
  for(const section of ['devices','events','cone-operations','triangle-tasks']) assert.deepEqual(detailRoute(`/${section}/17`),{section:`/${section}`,id:17})
  for(const path of ['/devices/0','/devices/-1','/devices/1.2','/devices/9007199254740992','/devices/1/remove','//devices/1','/events/not-a-number','/users/1']) assert.equal(detailRoute(path),undefined)
})
test('deep link survives login and logout; restricted page gives an explicit permission state',async()=>{
  const auth=await import('../src/services/auth.ts');const router=await import('../src/router.ts');const {nextTick}=await import('../node_modules/vue/index.js')
  const original=globalThis.fetch;globalThis.fetch=async()=>new Response('[]')
  try {
    auth.clearSession();await nextTick()
    router.navigate('/cone-operations/17');assert.equal(router.route.value,'/login')
    auth.setSession('fixture-phase9',3600,{id:19,username:'viewer',role:'viewer'});await nextTick()
    assert.equal(router.route.value,'/cone-operations/17')
    router.navigate('/devices/25');assert.equal(router.route.value,'/devices/25')
    router.navigate('/operation-logs');assert.equal(router.route.value,'/dashboard');assert.equal(router.permissionDenied.value,true)
    router.navigate('/events/23');assert.equal(router.permissionDenied.value,false)
    auth.clearSession();await nextTick();assert.equal(router.route.value,'/login')
  } finally {auth.clearSession();await nextTick();globalThis.fetch=original}
})
test('history reversal preserves original samples and keeps track kinds distinct',()=>{
  const samples=[{position:{coordinates:[106.6,29.6]}},{position:{coordinates:[106.5,29.5]}}]
  const before=JSON.stringify(samples)
  const history=trackGeometry(samples,'h','history',true)
  assert.deepEqual(history.geometry.coordinates,[[106.5,29.5],[106.6,29.6]])
  assert.equal(history.kind,'history');assert.equal(trackGeometry(samples,'m','track').kind,'track')
  assert.equal(JSON.stringify(samples),before)
  assert.equal(trackGeometry([],'h','history'),undefined)
  assert.equal(trackGeometry(samples.slice(0,1),'h','history'),undefined)
  assert.equal(trackGeometry([...samples,{position:{coordinates:[NaN,91]}}],'h','history'),undefined)
})
test('track queries retain explicit time bounds and enforce the 1000 point limit',()=>{
  const params=new URLSearchParams(trackTimeQuery('2026-10-14T10:00:00+08:00','2026-10-14T11:00:00+08:00'))
  assert.equal(params.get('start_time'),'2026-10-14T02:00:00.000Z');assert.equal(params.get('end_time'),'2026-10-14T03:00:00.000Z');assert.equal(params.get('limit'),'1000')
  assert.throws(()=>trackTimeQuery('',''),/有效/)
  assert.throws(()=>trackTimeQuery('2026-10-15T00:00:00Z','2026-10-14T00:00:00Z'),/有效/)
})
