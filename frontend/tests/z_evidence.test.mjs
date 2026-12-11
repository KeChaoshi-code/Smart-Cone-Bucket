import test from 'node:test'
import assert from 'node:assert/strict'
import { reactive, nextTick } from 'vue'
import { setupFixture } from './sfc-fixture.mjs'

test('changing event rejects delayed evidence and image from the previous event', async () => {
  const originalFetch=globalThis.fetch,create=URL.createObjectURL,revoke=URL.revokeObjectURL
  let finishImage,finishOldList
  const imageResponse=new Promise(resolve=>{finishImage=resolve})
  const oldList=new Promise(resolve=>{finishOldList=resolve})
  globalThis.fetch=()=>imageResponse
  const created=[]
  URL.createObjectURL=blob=>{created.push(blob);return 'blob:fixture'};URL.revokeObjectURL=()=>{}
  const props=reactive({eventId:1})
  let delayed=false
  const f=await setupFixture('../src/components/EventEvidence.vue',props,{}, {
    api:path=>path.includes('/1/')&&delayed?oldList:{total:1,items:[{record_id:path.includes('/1/')?10:20,device_code:'TEST'}]},
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    const opening=f.vm.open(10)
    delayed=true
    const listing=f.vm.load()
    props.eventId=2;await nextTick();await new Promise(resolve=>setImmediate(resolve))
    finishOldList({total:1,items:[{record_id:10}]})
    finishImage(new Response(new Blob(['old JPEG']),{headers:{'Content-Type':'image/jpeg'}}))
    await Promise.all([opening,listing])
    assert.equal(f.vm.items.value[0].record_id,20)
    assert.equal(f.vm.image.value,'')
    assert.equal(created.length,0)
    assert.equal(f.vm.selected.value,undefined)
    assert.equal(f.vm.error.value,'')
  } finally {f.cleanup();globalThis.fetch=originalFetch;URL.createObjectURL=create;URL.revokeObjectURL=revoke}
})

test('overview failure retains labelled prior results and successful retry clears the error', async () => {
  let fail=false
  const value={as_of:'2026-10-16T00:00:00Z',devices:{enabled:1,contacted:0,online:0,bound:0},routes:{total:0,by_status:{}},app_records:{task:0,snapshot:0,feedback:0},evidence_events:{total:0,by_status:{}}}
  const f=await setupFixture('../src/components/GatewayReadiness.vue',{}, {},{
    api:()=>{if(fail)throw new Error('数据库暂不可用');return value},
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    fail=true;await f.vm.load()
    assert.equal(f.vm.summary.value.devices.enabled,1)
    assert.equal(f.vm.error.value,'数据库暂不可用')
    fail=false;await f.vm.load()
    assert.equal(f.vm.error.value,'')
  } finally {f.cleanup()}
})
