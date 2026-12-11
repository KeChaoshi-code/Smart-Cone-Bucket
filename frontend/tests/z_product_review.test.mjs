import test from 'node:test'
import assert from 'node:assert/strict'
import { outcomes,workQueue,locationCoverage,csvCell,eventEvidenceCsv,sourceBreakdown } from '../src/services/product-insights.ts'
import { navigationTarget,queryId } from '../src/services/navigation.ts'
import { metrics } from '../src/services/labels.ts'
const now=Date.parse('2026-10-14T12:00:00Z'),day=86400000
const event=(id,changes={})=>({id,event_code:`E-${id}`,title:'道路事故',event_status:'pending',event_type:'traffic_accident',road_name:'服务区',severity:'high',created_at:new Date(now-day).toISOString(),location:{type:'Point',coordinates:[106.55,29.56]},...changes})
test('outcome cohorts exclude invalid, old, future and malformed records; empty is no sample',()=>{
  const events=[event(1,{event_status:'closed',closed_at:new Date(now-23*3600000).toISOString()}),event(2),event(3,{event_status:'invalid'}),event(4,{created_at:new Date(now-31*day).toISOString()}),event(5,{created_at:new Date(now+day).toISOString()}),event(6,{created_at:'bad'})]
  assert.deepEqual(outcomes(events,now),{total:2,closed:1,rate:.5,medianMinutes:60,durationSamples:1})
  assert.deepEqual(outcomes([],now),{total:0,closed:0,rate:null,medianMinutes:null,durationSamples:0})
})
test('closure duration uses actual close timestamps and drops impossible samples',()=>{
  const events=[event(1,{event_status:'closed',closed_at:new Date(now-23*3600000).toISOString()}),event(2,{event_status:'closed',closed_at:new Date(now-21*3600000).toISOString()}),event(3,{event_status:'closed'}),event(4,{event_status:'closed',closed_at:new Date(now+day).toISOString()}),event(5,{event_status:'closed',closed_at:new Date(now-2*day).toISOString()})]
  assert.equal(outcomes(events,now).medianMinutes,120);assert.equal(outcomes(events,now).durationSamples,2)
  assert.equal(outcomes(events,now).closed,5)
})
test('work queue prioritizes urgent risk and distinguishes task completion from event closure',()=>{
  const events=[event(1,{severity:'low'}),event(2,{severity:'critical',created_at:new Date(now-1000).toISOString()}),event(3,{event_status:'active'}),event(4,{event_status:'closed'}),event(5,{event_status:'active'})]
  const tasks=[{id:10,task_code:'T10',event_id:3,task_status:'completed'},{id:11,task_code:'T11',event_id:5,task_status:'deployed'}]
  const queue=workQueue(events,tasks,[],now)
  assert.equal(queue[0].id,'event-2');assert.ok(queue.find(q=>q.id==='event-1').overdue)
  assert.equal(queue.find(q=>q.id==='event-3').reason,'设施任务已完成，待事件复核')
  assert.ok(!queue.some(q=>q.id==='event-4'||q.id==='event-5'))
})
test('failed tasks have direct detail links, without reviving ended events',()=>{
  const queue=workQueue([event(1,{event_status:'active'}),event(2,{event_status:'closed'})],[{id:7,task_code:'failed-7',event_id:1,task_status:'failed',created_at:new Date(now-day).toISOString()},{id:8,event_id:2,task_status:'failed'}],[],now)
  assert.equal(queue.length,1);assert.equal(queue[0].path,'/triangle-tasks/7')
})
test('metrics and map coverage exclude disabled and orphan status records',()=>{
  const devices=[{id:1,enabled:true},{id:2,enabled:false},{id:3,enabled:true}]
  const status={online_status:'online',work_status:'deployed',health_status:'normal',warning_state:'none',current_position:{coordinates:[106.5,29.5]}}
  const statuses=new Map([[1,status],[2,status],[3,{...status,current_position:null}],[999,status]])
  assert.equal(metrics(devices,statuses,[])[1].value,2)
  assert.deepEqual(locationCoverage(devices,statuses),{total:2,located:1,missing:1})
})
test('CSV preserves UTF-8, neutralizes formulas and exports only authorized event data',()=>{
  for(const text of ['=cmd',' +cmd','\t@cmd','-cmd','\r=cmd'])assert.ok(csvCell(text).startsWith('"\''))
  assert.equal(csvCell(-73.2),'"-73.2"');assert.equal(csvCell('道路"事故'),'"道路""事故"')
  const csv=eventEvidenceCsv([event(1,{title:'=malicious',device_token_hash:'private fixture',password_hash:'private fixture'})],now)
  assert.ok(csv.startsWith('\uFEFF'));assert.ok(csv.includes('"\'=malicious"'));assert.ok(!csv.includes('private fixture'))
})
test('source evidence preserves unmarked data and lane without claiming field validation',()=>{
  const events=[event(1,{source:'worker',lane:3}),event(2,{source:'manual'}),event(3),event(4,{source:'worker'}),event(5,{source:'simulator',event_status:'invalid'})]
  assert.deepEqual(new Map(sourceBreakdown(events,now).map(row=>[row.source,row.count])),new Map([['manual',1],['worker',2],['未标注',1]]))
  const csv=eventEvidenceCsv(events,now)
  assert.ok(csv.includes('上报来源代码'));assert.ok(csv.includes('"worker","3"'));assert.ok(csv.includes('测试/演示记录未单独排除'))
})
test('creation links retain event context, reject unsafe IDs and external targets',()=>{
  const result=navigationTarget('/triangle-tasks?create=1&event_id=17')
  assert.equal(result.path,'/triangle-tasks');assert.equal(queryId(result.query,'event_id'),17)
  for(const value of ['0','-1','1.5','9007199254740992','17e0'])assert.equal(queryId(new URLSearchParams({event_id:value}),'event_id'),undefined)
  for(const target of ['https://external.test','//external.test','/\\external.test'])assert.equal(navigationTarget(target).path,'/not-found')
})
test('context links survive login and navigation query is separate from page selection',async()=>{
  const auth=await import('../src/services/auth.ts'),router=await import('../src/router.ts'),{nextTick}=await import('../node_modules/vue/index.js')
  const original=globalThis.fetch;globalThis.fetch=async()=>new Response('[]')
  try {
    auth.clearSession();await nextTick();router.navigate('/triangle-tasks?create=1&event_id=17')
    assert.equal(router.route.value,'/login')
    auth.setSession('review-context-fixture',3600,{id:1,username:'operator',role:'operator'});await nextTick()
    assert.equal(router.route.value,'/triangle-tasks');assert.equal(router.routeQuery.value.get('event_id'),'17')
    const context=router.routeQuery.value;router.navigate('/triangle-tasks?create=1&event_id=17');assert.equal(router.routeQuery.value,context)
    router.navigate('/triangle-tasks/23');assert.equal(router.route.value,'/triangle-tasks/23')
  } finally {auth.clearSession();await nextTick();globalThis.fetch=original}
})
