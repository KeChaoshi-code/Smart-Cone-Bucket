import test from 'node:test'
import assert from 'node:assert/strict'
import { acceptsRecord, timestampOrder } from '../src/services/record-order.ts'

test('database microsecond ordering and task revisions reject delayed records', () => {
  assert.ok(timestampOrder('2026-10-13T00:00:00.000002Z') > timestampOrder('2026-10-13T00:00:00.000001Z'))
  assert.equal(timestampOrder('2026-10-13T08:00:00.123456+08:00'),timestampOrder('2026-10-13T00:00:00.123456Z'))
  assert.equal(acceptsRecord({revision:5},{revision:4}),false)
  assert.equal(acceptsRecord({updated_at:'2026-10-13T00:00:00.123456Z'},{updated_at:'2026-10-13T00:00:00.123455Z'}),false)
})

test('temporary status failures retain known markers; authoritative 404 removes them', async () => {
  const auth = await import('../src/services/auth.ts')
  const { data, applyRealtime, refresh } = await import('../src/services/data.ts')
  const { nextTick } = await import('../node_modules/vue/index.js')
  const originalFetch = globalThis.fetch
  const device = { id: 71, device_code: 'Review-71', updated_at: '2026-10-13T00:00:00Z' }
  const status = { device_id: 71, updated_at: '2026-10-13T00:00:02Z', position_recorded_at: '2026-10-13T00:00:02Z',
    current_position: { type: 'Point', coordinates: [116.4, 39.9] }, speed: 2, heading: 45, position_accuracy: 0.5 }
  let statusCode = 200
  let statusPayload = status
  globalThis.fetch = async url => {
    if(url.startsWith('/api/v1/device-statuses?'))return new Response('{}',{status:404})
    if (url.includes('/status')) return new Response(JSON.stringify(statusCode === 200 ? statusPayload : {}), { status: statusCode })
    return new Response(JSON.stringify(url.startsWith('/api/v1/devices?') ? [device] : []))
  }
  const settle = async () => {
    for (let i = 0; i < 200; i++) { if (!data.loading) return; await new Promise(resolve => setTimeout(resolve, 1)) }
    throw new Error('Refresh failed to settle')
  }
  try {
    auth.setSession('fixture-partial-refresh', 3600, { id: 1, username: 'fixture', role: 'viewer' })
    await nextTick(); await settle()
    statusCode = 503; await refresh()
    assert.equal(data.statusErrors, 1)
    assert.deepEqual([...data.statuses.get(71).current_position.coordinates], [116.4, 39.9])
    // New heartbeat metadata can contain an older position sample. Keep its
    // coordinates and measurements together, for both broadcasts and snapshots.
    applyRealtime({ type: 'device_status_updated', timestamp: '2026-10-13T00:00:03Z', data: { status: {
      ...status, updated_at: '2026-10-13T00:00:03Z', position_recorded_at: '2026-10-13T00:00:01Z',
      current_position: { type: 'Point', coordinates: [0, 0] }, speed: 9, heading: 180, position_accuracy: 10,
    } } })
    assert.equal(data.statuses.get(71).speed, 2)
    assert.equal(data.statuses.get(71).heading, 45)
    assert.equal(data.statuses.get(71).position_accuracy, 0.5)
    statusCode = 200
    statusPayload = { ...status, updated_at: '2026-10-13T00:00:04Z', position_recorded_at: '2026-10-13T00:00:01Z',
      current_position: { type: 'Point', coordinates: [0, 0] }, speed: 9, heading: 180, position_accuracy: 10 }
    await refresh()
    assert.deepEqual([...data.statuses.get(71).current_position.coordinates], [116.4, 39.9])
    assert.equal(data.statuses.get(71).position_recorded_at, status.position_recorded_at)
    assert.equal(data.statuses.get(71).speed, 2)
    statusCode = 404; await refresh()
    assert.equal(data.statuses.has(71), false)
    assert.equal(data.statusErrors, 0)
  } finally { auth.clearSession(); await nextTick(); globalThis.fetch = originalFetch }
})

test('refresh coalesces requests without losing notifications or reverting newer task snapshots', async () => {
  // Browser globals and extensionless TS resolution are installed by session tests.
  const auth=await import('../src/services/auth.ts')
  const {data,applyRealtime,refresh}=await import('../src/services/data.ts')
  const {nextTick}=await import('../node_modules/vue/index.js')
  const originalFetch=globalThis.fetch
  const user={id:1,username:'fixture',role:'viewer'}
  const device={id:1,device_code:'Triangle-fixture',name:'fixture',device_type:'triangle',enabled:true,created_at:'2026-10-13T00:00:00Z',updated_at:'2026-10-13T00:00:00.000001Z'}
  const task={id:1,revision:1,task_status:'created'}
  let release;let first=true;let reads=0
  const gate=new Promise(resolve=>{release=resolve})
  globalThis.fetch=async url=>{
    if(url.startsWith('/api/v1/device-statuses?'))return new Response('{}',{status:404})
    if (url.startsWith('/api/v1/devices?')) { reads++;if(first){first=false;await gate} }
    const result=url.includes('/status') ? {device_id:1,updated_at:device.updated_at,position_recorded_at:'2026-10-13T00:00:01Z',current_position:{type:'Point',coordinates:[116.4,39.9]}} : url.startsWith('/api/v1/devices?') ? [device] : url.startsWith('/api/v1/triangle-tasks?') ? [task] : []
    return new Response(JSON.stringify(result),{headers:{'Content-Type':'application/json'}})
  }
  const settle=async()=>{for(let i=0;i<200;i++){if(!data.loading)return;await new Promise(r=>setTimeout(r,1))}throw new Error('Refresh failed to settle')}
  try {
    auth.setSession('fixture-data',3600,user);await nextTick();assert.equal(data.loading,true)
    applyRealtime({type:'triangle_task_updated',timestamp:'2026-10-13T00:00:03Z',data:{triangle_task:{...task,revision:3,task_status:'completed'}}})
    await refresh();release();await settle()
    assert.ok(reads>=2);assert.equal(data.tasks[0].task_status,'completed');assert.equal(data.tasks[0].revision,3)
    applyRealtime({type:'triangle_task_updated',timestamp:'2026-10-13T00:00:04Z',data:{triangle_task:{...task,revision:2,task_status:'deploying'}}})
    assert.equal(data.tasks[0].task_status,'completed')
    applyRealtime({type:'device_status_updated',timestamp:'2026-10-13T00:00:04Z',data:{status:{device_id:1,updated_at:'2026-10-13T00:00:00.000002Z',position_recorded_at:'2026-10-13T00:00:00Z',current_position:{type:'Point',coordinates:[0,0]}}}})
    assert.deepEqual([...data.statuses.get(1).current_position.coordinates],[116.4,39.9])
  } finally {release();auth.clearSession();await nextTick();globalThis.fetch=originalFetch}
})

test('bulk status reads avoid per-device HTTP requests and keep known positions on failure',async()=>{
  const auth=await import('../src/services/auth.ts'),{data,refresh}=await import('../src/services/data.ts'),{nextTick}=await import('../node_modules/vue/index.js')
  const original=globalThis.fetch
  let code=200,singleReads=0,bulkReads=0
  const devices=Array.from({length:40},(_,i)=>({id:i+1,enabled:true}))
  const statuses=devices.map(d=>({device_id:d.id,updated_at:'2026-10-14T00:00:00Z',current_position:{type:'Point',coordinates:[106.5,29.5]},position_recorded_at:'2026-10-14T00:00:00Z'}))
  globalThis.fetch=async url=>{
    if(url.includes('/status'))singleReads++
    if(url.startsWith('/api/v1/device-statuses?')){bulkReads++;return new Response(JSON.stringify(code===200?statuses:{}),{status:code})}
    return new Response(JSON.stringify(url.startsWith('/api/v1/devices?')?devices:[]))
  }
  try {
    auth.setSession('bulk-fixture',3600,{id:1,username:'review',role:'viewer'});await nextTick()
    for(let i=0;i<200&&data.loading;i++)await new Promise(resolve=>setTimeout(resolve,1))
    assert.equal(data.statuses.size,40);assert.equal(singleReads,0);assert.equal(bulkReads,1)
    code=503;await refresh();assert.equal(data.statuses.size,40);assert.equal(data.statusErrors,40);assert.equal(singleReads,0)
    code=200;statuses.pop();await refresh();assert.equal(data.statuses.has(40),false);assert.equal(data.statusErrors,0)
  } finally {auth.clearSession();await nextTick();globalThis.fetch=original}
})
