import test from 'node:test'
import assert from 'node:assert/strict'
import { nextTick, reactive } from 'vue'
import { validRoute, routeBudget, controlBlockReason } from '../src/services/gateway.ts'
import { setupFixture } from './sfc-fixture.mjs'

test('video indicator requires a fresh complete cloud frame, not just a camera or stream URL', async () => {
  const remove = document.removeEventListener
  document.removeEventListener = () => {}
  const props = reactive({snapshot:{video:{enabled:true,transport:'udp',frames:0,frame_age_ms:null}},
    videoUrl:'/video/stream',imageUrl:'',stale:false})
  const f = await setupFixture('../src/components/GatewayMediaPanel.vue', props)
  try {
    assert.equal(!!f.vm.receiving.value, false)
    props.snapshot.video.frames = 1
    props.snapshot.video.frame_age_ms = 100
    assert.equal(!!f.vm.receiving.value, true)
    props.snapshot.video.frame_age_ms = 2100
    assert.equal(!!f.vm.receiving.value, false)
    props.snapshot.video.frame_age_ms = 100
    props.stale = true
    assert.equal(!!f.vm.receiving.value, false)
  } finally { f.cleanup(); document.removeEventListener = remove }
})

test('route validation enforces firmware distances, angles, waits and total timeout', () => {
  assert.equal(validRoute([{action:'forward',value:30},{action:'left',value:90},{action:'wait',value:500}]),true)
  assert.equal(routeBudget([{action:'forward',value:30}]),12100)
  for (const steps of [[],[{action:'forward',value:501}],[{action:'left',value:181}],[{action:'wait',value:99}],Array.from({length:13},()=>({action:'wait',value:100})),Array.from({length:3},()=>({action:'forward',value:500}))]) assert.equal(validRoute(steps),false)
})

test('custom route defaults to both cone targets, preserves every step and allows automatic enable preparation', async () => {
  const add=document.addEventListener,remove=document.removeEventListener,removeWindow=window.removeEventListener
  document.addEventListener=()=>{};document.removeEventListener=()=>{};window.removeEventListener=()=>{}
  const state={device_code:'MASTER',device_type:'master_cone',online:true,age_s:0,hold:null,pending:null,
    cooperation:{state:'idle',nodes:[],index:0,reason:''},status:{armed:false,moving:false,deployment_state:'idle',deployment_capable:true,
      cooperation_capable:true,event_replay_capable:true,slaves:[{device_code:'SLAVE',device_type:'slave_cone',online:true,boot_id:'12345678',armed:false,moving:false,task_state:'idle'}]}}
  const f=await setupFixture('../src/views/GatewayConsoleView.vue',{}, {devices:[{id:1,device_code:'MASTER',device_type:'master_cone',enabled:true}]}, {
    api:path=>path.includes('/records?')?[]:state,
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    f.vm.steps.value=[{action:'forward',value:30},{action:'right',value:90},{action:'wait',value:500}]
    f.vm.taskPhase.value='recovery'
    assert.equal(f.vm.useRelay.value,true)
    assert.equal(f.vm.routeBlocked.value,'')
    await f.vm.runRoute()
    const calls=f.io.requests.filter(([path])=>path.endsWith('/cooperation/start'))
    assert.equal(calls.length,1)
    const payload=JSON.parse(calls[0][1].body)
    assert.equal(payload.task_phase,'recovery')
    assert.deepEqual(payload.nodes.map(node=>node.target_device_code),['MASTER','SLAVE'])
    assert.ok(payload.nodes.every(node=>node.pwm===70))
    assert.deepEqual(payload.nodes[0].steps,f.vm.steps.value)
    assert.deepEqual(payload.nodes[1].steps,f.vm.steps.value)
    assert.equal(f.io.requests.some(([path])=>path.endsWith('/command')),false)
    f.vm.snapshot.value.status.slaves[0].online=false
    assert.match(f.vm.routeBlocked.value,/从桶离线/)
    await f.vm.runRoute()
    assert.equal(f.io.requests.filter(([path])=>path.endsWith('/cooperation/start')).length,1)
    f.vm.routeScope.value='single'
    assert.equal(f.vm.useRelay.value,false)
    assert.match(f.vm.routeBlocked.value,/启用控制/)
    f.vm.snapshot.value.status.armed=true
    assert.equal(f.vm.routeBlocked.value,'')
    await f.vm.runRoute()
    const command=f.io.requests.filter(([path])=>path.endsWith('/command'))
    assert.equal(command.length,1)
    assert.equal(JSON.parse(command[0][1].body).target_device_code,'MASTER')
    assert.deepEqual(JSON.parse(command[0][1].body).steps,f.vm.steps.value)
    f.vm.routeScope.value='auto'
    f.vm.snapshot.value.cooperation={state:'running',index:1,nodes:[{target_device_code:'MASTER',task_id:'master-route'},{target_device_code:'SLAVE',task_id:'slave-route'}],reason:''}
    f.vm.snapshot.value.status.deployment_state='deployed'
    Object.assign(f.vm.snapshot.value.status.slaves[0],{online:true,task_id:'slave-route',task_state:'deploying',step:1,total:2,step_progress_percent:50})
    assert.equal(f.vm.routeNode.value.target_device_code,'SLAVE')
    assert.equal(f.vm.routeProgress.value,25)
    f.vm.snapshot.value.status.slaves[0].task_id='previous-route'
    assert.equal(f.vm.routeProgress.value,0)
  } finally {f.cleanup();document.addEventListener=add;document.removeEventListener=remove;window.removeEventListener=removeWindow}
})

test('a triangle never inherits cone relay even if a malformed status lists slaves', async () => {
  const add=document.addEventListener,remove=document.removeEventListener,removeWindow=window.removeEventListener
  document.addEventListener=()=>{};document.removeEventListener=()=>{};window.removeEventListener=()=>{}
  const f=await setupFixture('../src/views/GatewayConsoleView.vue',{}, {devices:[{id:1,device_code:'TRIANGLE',device_type:'triangle',enabled:true}]}, {
    api:path=>path.includes('/records?')?[]:{device_code:'TRIANGLE',device_type:'triangle',online:true,age_s:0,status:{cooperation_capable:true,slaves:[{device_code:'SLAVE',device_type:'slave_cone',online:true}]}},
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    assert.equal(f.vm.routeSlave.value,undefined)
    assert.equal(f.vm.useRelay.value,false)
  } finally {f.cleanup();document.addEventListener=add;document.removeEventListener=remove;window.removeEventListener=removeWindow}
})

test('r7 custom routes select distance mode and preserve independent slave steps and launch distance', async () => {
  const add=document.addEventListener,remove=document.removeEventListener,removeWindow=window.removeEventListener
  document.addEventListener=()=>{};document.removeEventListener=()=>{};window.removeEventListener=()=>{}
  const state={device_code:'MASTER',device_type:'master_cone',online:true,age_s:0,hold:null,pending:null,
    cooperation:{state:'idle',nodes:[],index:0,reason:''},status:{armed:false,moving:false,deployment_state:'idle',
      cooperation_capable:true,event_replay_capable:true,distance_cooperation_capable:true,
      slaves:[{device_code:'SLAVE',device_type:'slave_cone',online:true,boot_id:'12345678',armed:false,moving:false,task_state:'idle'}]}}
  const f=await setupFixture('../src/views/GatewayConsoleView.vue',{}, {devices:[{id:1,device_code:'MASTER',device_type:'master_cone',enabled:true}]}, {api:path=>path.includes('/records?')?[]:state})
  try {
    await new Promise(resolve=>setImmediate(resolve))
    f.vm.steps.value=[{action:'forward',value:50}]
    f.vm.slaveSteps.value=[{action:'backward',value:30},{action:'wait',value:500}]
    f.vm.launchDistance.value=20
    assert.equal(f.vm.useDistance.value,true)
    assert.equal(f.vm.routeBlocked.value,'')
    await f.vm.runRoute()
    const request=f.io.requests.find(([path])=>path.endsWith('/cooperation/start'))
    const payload=JSON.parse(request[1].body)
    assert.equal(payload.execution_mode,'distance')
    assert.equal(payload.launch_distance_cm,20)
    assert.deepEqual(payload.nodes[0].steps,f.vm.steps.value)
    assert.deepEqual(payload.nodes[1].steps,f.vm.slaveSteps.value)
    f.vm.launchDistance.value=51
    assert.match(f.vm.routeBlocked.value,/不能超过/)
    await f.vm.runRoute()
    assert.equal(f.io.requests.filter(([path])=>path.endsWith('/cooperation/start')).length,1)
    f.vm.routeScope.value='sequential'
    assert.equal(f.vm.useDistance.value,false)
    assert.equal(f.vm.useRelay.value,true)
  } finally {f.cleanup();document.addEventListener=add;document.removeEventListener=remove;window.removeEventListener=removeWindow}
})

test('control requires fresh communication and actual firmware readiness', () => {
  const state = {online:true,age_s:1,status:{armed:true,hold_capable:true,deployment_capable:true,camera_online:true,video_capable:true,lamp_capable:true}}
  assert.equal(controlBlockReason(state,200,'forward'),'')
  assert.match(controlBlockReason(state,3000,'forward'),/同步/)
  assert.match(controlBlockReason({...state,age_s:7},1500,'forward'),/8秒/)
  assert.match(controlBlockReason({...state,status:{armed:true}},0,'forward'),/固件/)
  assert.match(controlBlockReason(state,0,'snapshot'),/禁用/)
  assert.equal(controlBlockReason({...state,status:{...state.status,armed:false}},0,'snapshot'),'')
  assert.match(controlBlockReason({...state,status:{...state.status,deployment_state:'deploying'}},0,'deploy'),/路线/)
  assert.match(controlBlockReason({...state,status:{...state.status,camera_online:false}},0,'video/start'),/相机/)
  const group={...state,status:{...state.status,distance_cooperation:{state:'both_running'}}}
  assert.match(controlBlockReason(group,0,'pause'),/距离协同/)
  assert.match(controlBlockReason(group,0,'forward'),/整组停止/)
  assert.equal(controlBlockReason(group,0,'stop'),'')
})

test('failed status sync ends remote hold, blocks new movement and recovers after retry', async () => {
  const add=document.addEventListener,remove=document.removeEventListener,removeWindow=window.removeEventListener
  document.addEventListener=()=>{};document.removeEventListener=()=>{};window.removeEventListener=()=>{}
  let failStatus=false,failRecords=false
  const state={online:true,age_s:0,status:{armed:true,hold_capable:true},video:{},history:[]}
  const f=await setupFixture('../src/views/GatewayConsoleView.vue',{}, {devices:[{id:1,device_code:'TEST',device_type:'master_cone',enabled:true}]}, {
    api:path=>{
      if(path.includes('/records?')) {if(failRecords)throw new Error('记录服务暂不可用');return []}
      if(path.endsWith('/command'))return {command_id:'fixture'}
      if(failStatus)throw new Error('状态服务暂不可用')
      return state
    },
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    assert.equal(f.vm.blocked('forward'),'')
    failRecords=true;await f.vm.load()
    assert.equal(f.vm.blocked('forward'),'')
    assert.ok(f.vm.recordsError.value)
    await f.vm.beginHold('forward',{currentTarget:{setPointerCapture(){}},pointerId:1})
    await new Promise(resolve=>setImmediate(resolve))
    failStatus=true;await f.vm.load()
    assert.match(f.vm.blocked('forward'),/同步/)
    assert.ok(f.vm.statusError.value)
    const writes=f.io.requests.filter(([path])=>path.endsWith('/command'))
    assert.equal(JSON.parse(writes.at(-1)[1].body).phase,'end')
    const before=writes.length
    await f.vm.command('forward')
    assert.equal(f.io.requests.filter(([path])=>path.endsWith('/command')).length,before)
    failStatus=false;failRecords=false;await f.vm.load()
    assert.equal(f.vm.blocked('forward'),'')
    assert.equal(f.vm.statusError.value,'');assert.equal(f.vm.recordsError.value,'')
  } finally {f.cleanup();document.addEventListener=add;document.removeEventListener=remove;window.removeEventListener=removeWindow}
})

test('stop cancels an offline relay despite stale status and busy controls, without claiming a physical stop', async () => {
  const add=document.addEventListener,remove=document.removeEventListener,removeWindow=window.removeEventListener
  document.addEventListener=()=>{};document.removeEventListener=()=>{};window.removeEventListener=()=>{}
  const state={device_code:'MASTER',device_type:'master_cone',online:false,age_s:60,status:{},
    cooperation:{state:'running',nodes:[{target_device_code:'MASTER'}],index:0,reason:''}}
  const stop={status:'unavailable',command_id:null,target_device_code:'MASTER',unavailable_targets:[{device_code:'MASTER',reason:'device_offline'}]}
  const f=await setupFixture('../src/views/GatewayConsoleView.vue',{}, {devices:[{id:1,device_code:'MASTER',device_type:'master_cone',enabled:true}]}, {
    api:path=>{
      if(path.includes('/records?'))return []
      if(path.endsWith('/command')) {
        state.cooperation={...state.cooperation,state:'aborted',stop_request:stop}
        return {task_cancelled:true,command_id:null,status:'cancelled',stop_request:stop,cooperation:state.cooperation}
      }
      return state
    },
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    assert.match(f.vm.blocked('forward'),/接力任务占用/)
    f.vm.statusError.value='状态读取失败';f.vm.pendingActions.value=1
    f.vm.error.value='旧的占用提示'
    await f.vm.command('stop')
    await new Promise(resolve=>setImmediate(resolve))
    const writes=f.io.requests.filter(([path])=>path.endsWith('/command'))
    assert.equal(writes.length,1)
    assert.equal(JSON.parse(writes[0][1].body).action,'stop')
    assert.equal(writes[0][1].keepalive,true)
    assert.equal(f.vm.snapshot.value.cooperation.state,'aborted')
    assert.equal(f.vm.error.value,'')
    assert.match(f.vm.notice.value,/任务已取消.*占用已释放/)
    assert.match(f.vm.notice.value,/停车指令未能入队/)
    assert.doesNotMatch(f.vm.notice.value,/已停车|已入队：null|undefined/)
    assert.doesNotMatch(f.vm.blocked('forward'),/接力任务占用/)
  } finally {f.cleanup();document.addEventListener=add;document.removeEventListener=remove;window.removeEventListener=removeWindow}
})

test('relay stop reports queued and partial delivery separately from task cancellation', async () => {
  const add=document.addEventListener,remove=document.removeEventListener,removeWindow=window.removeEventListener
  document.addEventListener=()=>{};document.removeEventListener=()=>{};window.removeEventListener=()=>{}
  const stop={status:'partial',command_id:'fixture-stop',target_device_code:'MASTER',unavailable_targets:[{device_code:'SLAVE',reason:'slave_offline'}]}
  const state={device_code:'MASTER',device_type:'master_cone',online:false,age_s:60,status:{},
    cooperation:{state:'blocked',nodes:[{target_device_code:'MASTER'}],index:0,reason:''}}
  const f=await setupFixture('../src/views/GatewayConsoleView.vue',{}, {devices:[{id:1,device_code:'MASTER',device_type:'master_cone',enabled:true}]}, {
    api:path=>{
      if(path.includes('/records?'))return []
      if(path.endsWith('/cooperation/control')) {
        state.cooperation={...state.cooperation,state:'aborted',stop_request:stop}
        return state.cooperation
      }
      return state
    },
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    f.vm.statusError.value='状态读取失败'
    await f.vm.cooperation('control',{action:'stop'})
    assert.match(f.vm.notice.value,/占用已释放/)
    assert.match(f.vm.notice.value,/SLAVE.*未能入队/)
    assert.doesNotMatch(f.vm.notice.value,/已停车/)
    assert.match(f.vm.cancelledTaskNotice({...stop,status:'queued'}),/停车指令已入队：fixture-stop/)
    assert.equal(f.vm.snapshot.value.cooperation.state,'aborted')
  } finally {f.cleanup();document.addEventListener=add;document.removeEventListener=remove;window.removeEventListener=removeWindow}
})

test('leaving the console sends a keepalive stop that is not cancelled by unmount', async () => {
  const add = document.addEventListener, remove = document.removeEventListener, removeWindow = window.removeEventListener
  document.addEventListener = ()=>{}; document.removeEventListener = ()=>{}; window.removeEventListener = ()=>{}
  const snapshot = {online:true,age_s:0,status:{armed:true,hold_capable:true},history:[],snapshot:null,video:{enabled:false,fps:0,frames:0,frame_age_ms:null}}
  const f = await setupFixture('../src/views/GatewayConsoleView.vue',{}, {devices:[{id:1,device_code:'CONE-TEST',device_type:'master_cone',enabled:true}]}, {
    api: path => path.includes('/records?') ? [] : path.endsWith('/command') ? {command_id:'fixture-command'} : snapshot,
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    await f.vm.beginHold('forward',{currentTarget:{setPointerCapture(){}},pointerId:1})
    await new Promise(resolve=>setImmediate(resolve))
    f.unmount()
    const writes=f.io.requests.filter(([path])=>path.endsWith('/command'))
    assert.equal(writes.length,2)
    assert.equal(JSON.parse(writes[0][1].body).phase,'start')
    assert.equal(JSON.parse(writes[1][1].body).phase,'end')
    assert.equal(writes[1][1].keepalive,true)
    assert.equal(writes[1][1].signal.aborted,false)
  } finally {
    f.cleanup(); document.addEventListener=add; document.removeEventListener=remove; window.removeEventListener=removeWindow
  }
})

test('enlarging the media view preserves its stream and ends an active remote hold', async () => {
  const add=document.addEventListener,remove=document.removeEventListener,removeWindow=window.removeEventListener
  document.addEventListener=()=>{};document.removeEventListener=()=>{};window.removeEventListener=()=>{}
  const state={online:true,age_s:0,status:{armed:true,hold_capable:true},history:[],video:{}}
  const f=await setupFixture('../src/views/GatewayConsoleView.vue',{}, {devices:[{id:1,device_code:'CONSOLE-TEST',device_type:'master_cone',enabled:true}]}, {
    api:path=>path.includes('/records?') ? [] : path.endsWith('/command') ? {command_id:'fixture'} : state,
  })
  try {
    await new Promise(resolve=>setImmediate(resolve))
    const stream='/video/stream?device_code=CONSOLE-TEST&t=fixture'
    f.vm.videoURL.value=stream
    await f.vm.beginHold('forward',{currentTarget:{setPointerCapture(){}},pointerId:1})
    await new Promise(resolve=>setImmediate(resolve))
    f.vm.expandMedia()
    await new Promise(resolve=>setImmediate(resolve))
    assert.equal(f.vm.mediaExpanded.value,true)
    assert.equal(f.vm.videoURL.value,stream)
    const writes=f.io.requests.filter(([path])=>path.endsWith('/command'))
    assert.equal(writes.length,2)
    assert.equal(JSON.parse(writes[0][1].body).phase,'start')
    assert.equal(JSON.parse(writes[1][1].body).phase,'end')
    f.vm.expandMedia()
    assert.equal(f.vm.mediaExpanded.value,false)
    assert.equal(f.io.requests.filter(([path])=>path.endsWith('/command')).length,2)
    assert.equal(f.io.requests.filter(([path])=>/video\/(start|stop|session)$/.test(path)).length,0)
  } finally { f.cleanup();document.addEventListener=add;document.removeEventListener=remove;window.removeEventListener=removeWindow }
})

test('newly registered device stays selected when data refreshes an older linked target', async () => {
  const add = document.addEventListener, remove = document.removeEventListener, removeWindow = window.removeEventListener
  document.addEventListener = ()=>{}; document.removeEventListener = ()=>{}; window.removeEventListener = ()=>{}
  const old = {id:1,device_code:'CONE-OLD',device_type:'master_cone',enabled:true}
  const created = {id:2,device_code:'CONE-NEW',device_type:'master_cone',enabled:true}
  const f = await setupFixture('../src/views/GatewayConsoleView.vue', {}, {devices:[old]}, {
    api: path => path.includes('/records?') ? [] : {online:false,age_s:null,status:{},video:{},history:[]},
  })
  try {
    f.io.routeQuery.value = new URLSearchParams('device=CONE-OLD'); await nextTick()
    f.io.data.devices.push(created, {id:3,device_code:'SLAVE',device_type:'slave_cone',enabled:true}, {id:4,device_code:'DISABLED',device_type:'master_cone',enabled:false})
    f.vm.registrationOpen.value = true
    await f.vm.registered(created)
    assert.equal(f.vm.registrationOpen.value, false)
    assert.equal(f.vm.code.value, 'CONE-NEW')
    assert.match(f.vm.notice.value, /CONE-NEW.*已登记/)
    assert.equal(f.vm.devices.value.length, 2)
    f.io.data.devices[0] = {...old, name:'更新旧设备'}; await nextTick()
    assert.equal(f.vm.code.value, 'CONE-NEW')
    assert.ok(f.io.requests.some(([path])=>path === '/api/v1/gateway/devices/CONE-NEW'))
    f.io.routeQuery.value = new URLSearchParams('device=CONE-OLD'); await nextTick()
    assert.equal(f.vm.code.value, 'CONE-OLD')
  } finally {
    f.cleanup(); document.addEventListener=add; document.removeEventListener=remove; window.removeEventListener=removeWindow
  }
})

test('slave targets require gateway and slave online and never expose hold controls', async () => {
  const { targetSnapshot } = await import('../src/services/gateway.ts')
  const snapshot={device_code:'MASTER',device_type:'master_cone',online:true,age_s:0,status:{pause_capable:true,deployment_capable:true,slaves:[{device_code:'SLAVE',online:true,task_state:'deploying',task_id:'a'.repeat(32),task_revision:1,armed:true,moving:true}]},pending:null}
  const target=targetSnapshot(snapshot,'SLAVE')
  assert.equal(target.device_type,'slave_cone')
  assert.equal(target.status.deployment_state,'deploying')
  assert.match(controlBlockReason(target,0,'forward'),/从锥桶/)
  assert.equal(controlBlockReason(target,0,'pause'),'')
  assert.equal(targetSnapshot({...snapshot,online:false},'SLAVE').online,false)
  assert.equal(targetSnapshot({...snapshot,status:{...snapshot.status,slaves:[{device_code:'SLAVE',online:false,task_state:'unknown'}]}},'SLAVE').online,false)
  assert.equal(targetSnapshot(snapshot,'MASTER'),snapshot)
  assert.match(controlBlockReason({...target,status:{...target.status,deployment_state:'paused'}},0,'deploy'),/路线/)
  assert.equal(controlBlockReason({...target,status:{...target.status,deployment_state:'paused'}},0,'resume'),'')
})

test('control identifiers work without secure-context randomUUID on HTTP IP access', async () => {
  const {controlId}=await import('../src/services/gateway.ts')
  const descriptor=Object.getOwnPropertyDescriptor(globalThis,'crypto')
  const provider=globalThis.crypto
  try {
    Object.defineProperty(globalThis,'crypto',{configurable:true,value:{getRandomValues:provider.getRandomValues.bind(provider)}})
    const first=controlId(),second=controlId()
    assert.match(first,/^[0-9a-f]{32}$/)
    assert.notEqual(first,second)
  } finally {if(descriptor)Object.defineProperty(globalThis,'crypto',descriptor)}
})

test('r8 intervention panel requires both firmwares and emits explicit confirmation and bounded slave jog', async () => {
  const props=reactive({busy:false,stale:false,snapshot:{device_code:'MASTER',device_type:'master_cone',
    cooperation:{state:'paused',executionMode:'distance',group_command_id:'a'.repeat(32),manual_used:true,index:0,reason:'',nodes:[{target_device_code:'MASTER'},{target_device_code:'SLAVE'}]},
    status:{cooperation_capable:true,manual_intervention_capable:true,moving:false,
      distance_cooperation:{state:'paused',pause_ready:true,manual_active:false,manual_used:true},
      slaves:[{device_code:'SLAVE',intervention_capable:true,moving:false,manual_active:false}]}}})
  const f=await setupFixture('../src/components/GatewayCooperationPanel.vue',props)
  try {
    assert.equal(f.vm.intervention.value,true)
    assert.equal(f.vm.pauseReady.value,true)
    assert.equal(f.vm.requiresPosition.value,true)
    assert.equal(f.vm.positionConfirmed.value,false)
    f.vm.jogTarget.value='SLAVE'
    f.vm.jog('left')
    assert.deepEqual(f.io.emitted.find(([kind])=>kind==='jog')[1],{direction:'left',duration_ms:200,pwm:70,target_device_code:'SLAVE',task_id:'a'.repeat(32)})
    f.vm.positionConfirmed.value=true
    f.vm.control('resume')
    assert.equal(f.io.emitted.find(([kind])=>kind==='control')[1].position_confirmed,true)
    assert.equal(f.vm.positionConfirmed.value,false)
    props.snapshot.status.distance_cooperation.manual_active=true
    const count=f.io.emitted.length
    f.vm.jog('forward');assert.equal(f.io.emitted.length,count)
    f.vm.jog('stop');assert.equal(f.io.emitted.at(-1)[1].direction,'stop')
    props.stale=true;f.vm.jog('stop');assert.equal(f.io.emitted.at(-1)[1].direction,'stop')
    props.stale=false;props.snapshot.status.slaves[0].intervention_capable=false
    assert.equal(f.vm.intervention.value,false)
    assert.equal(f.vm.pauseReady.value,false)
  } finally {f.cleanup()}
})

test('r8 paused and transitional distance groups block ordinary hold commands', () => {
  for(const phase of ['pausing','paused','resuming']) {
    const snapshot={online:true,age_s:0,status:{armed:true,hold_capable:true,distance_cooperation:{state:phase}}}
    assert.match(controlBlockReason(snapshot,0,'forward'),/距离协同/)
    assert.equal(controlBlockReason(snapshot,0,'stop'),'')
  }
})
