import test from 'node:test'
import assert from 'node:assert/strict'

test('cone map draws observed lines and valid closed rings without changing positions',async()=>{
  const {geometryPath,geometryRings}=await import('../src/map/geometry.ts')
  const {project}=await import('../src/map/projection.ts')
  const line={type:'LineString',coordinates:[[116.4,39.9],[116.401,39.901],[116.402,39.902]]}
  const original=JSON.stringify(line)
  assert.ok(!geometryPath(line,project([116.4,39.9]),14,800,500).includes('Z'))
  const polygon={type:'Polygon',coordinates:[[[116.4,39.9],[116.401,39.9],[116.401,39.901],[116.4,39.9]]]}
  assert.ok(geometryPath(polygon,project([116.4,39.9]),14,800,500).endsWith('Z'))
  assert.deepEqual(geometryRings({type:'Polygon',coordinates:[line.coordinates]}),[])
  assert.equal(JSON.stringify(line),original)
})

test('parked point keys never collide with current device or triangle task keys',async()=>{
  const {markerKey}=await import('../src/map/marker-key.ts')
  const keys=['master_cone','cone_parked','event','task_actual'].map(kind=>markerKey({kind,id:1}))
  assert.equal(new Set(keys).size,4)
})

test('cone actions only manage records and cannot plan navigation targets',async()=>{
  const {coneActions}=await import('../src/services/cones.ts')
  assert.deepEqual(coneActions.active,['start-return','pause','abort'])
  assert.equal(coneActions.completed,undefined)
  for(const action of Object.values(coneActions).flat()) assert.ok(!/forward|backward|joystick|steer|navigate/.test(action))
})

test('cone broadcasts preserve newer members and regions, and logout clears them',async()=>{
  const auth=await import('../src/services/auth.ts')
  const {data,applyRealtime}=await import('../src/services/data.ts')
  const {nextTick}=await import('../node_modules/vue/index.js')
  const originalFetch=globalThis.fetch
  globalThis.fetch=async()=>new Response('[]')
  try {
    auth.setSession('cone-fixture',3600,{id:1,username:'fixture',role:'viewer'});await nextTick()
    for(let i=0;i<100&&data.loading;i++)await new Promise(resolve=>setTimeout(resolve,1))
    const current={id:12,revision:8,operation_status:'active',members:[{device_id:4,device_operation_status:'parked'}],actual_geometry:{type:'LineString',coordinates:[[0,0],[1,1]]}}
    applyRealtime({type:'cone_operation_updated',timestamp:'2026-10-13T00:00:00Z',data:{cone_operation:current}})
    applyRealtime({type:'cone_operation_updated',timestamp:'2026-10-13T00:00:01Z',data:{cone_operation:{...current,revision:7,operation_status:'grouping',members:[],actual_geometry:null}}})
    assert.equal(data.operations[0].revision,8)
    assert.equal(data.operations[0].members[0].device_operation_status,'parked')
    assert.equal(data.operations[0].actual_geometry.type,'LineString')
    auth.clearSession();await nextTick();assert.equal(data.operations.length,0)
  } finally {auth.clearSession();await nextTick();globalThis.fetch=originalFetch}
})
