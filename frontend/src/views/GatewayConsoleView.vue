<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { ElAlert, ElButton, ElDialog, ElTable, ElTableColumn } from 'element-plus'
import DeviceRegistration from '../components/DeviceRegistration.vue'
import GatewayMediaPanel from '../components/GatewayMediaPanel.vue'
import GatewayCooperationPanel from '../components/GatewayCooperationPanel.vue'
import UiIcon from '../components/UiIcon.vue'
import type { Device } from '../types'
import { data } from '../services/data'
import { api } from '../services/api'
import { formatTime } from '../services/labels'
import { navigate, routeQuery } from '../router'
import { routeBudget, validRoute, snapshotBlob, controlBlockReason, targetSnapshot, controlId } from '../services/gateway'
import type { GatewaySnapshot, RouteStep, StopRequest } from '../services/gateway'
defineProps<{ embedded?: boolean }>()

const devices = computed(() => data.devices.filter(device => device.device_type !== 'slave_cone' && device.enabled))
const code = ref('')
const selectedDevice = computed(() => devices.value.find(device => device.device_code === code.value))
const mediaExpanded = ref(false)
const recordTab = ref<'commands' | 'app'>('commands')
const registrationOpen = ref(false), registering = ref(false)
const snapshot = ref<GatewaySnapshot>()
const executor = ref('')
const controlSnapshot = computed(() => targetSnapshot(snapshot.value, executor.value === code.value ? '' : executor.value))
const executionStatus = computed(() => controlSnapshot.value?.status)
const taskPhase = ref('deployment')
const routeScope = ref<'auto' | 'single' | 'sequential' | 'distance'>('auto')
const launchDistance = ref(20)
const slaveSteps = ref<RouteStep[]>([{action:'forward',value:30}])
const routeSlave = computed(() => snapshot.value?.device_type === 'master_cone' && snapshot.value.status?.cooperation_capable === true
  ? snapshot.value.status.slaves?.find((slave: Record<string, any>) => slave.device_type === 'slave_cone' && slave.device_code !== code.value) : undefined)
const useRelay = computed(() => routeScope.value !== 'single' && !!routeSlave.value && executor.value === code.value)
const useDistance = computed(() => useRelay.value && (routeScope.value === 'distance' || routeScope.value === 'auto' && snapshot.value?.status?.distance_cooperation_capable === true))
const routeNode = computed(() => useRelay.value ? snapshot.value?.cooperation?.nodes[snapshot.value.cooperation.index] : undefined)
const routeStatus = computed(() => routeNode.value ? targetSnapshot(snapshot.value, routeNode.value.target_device_code)?.status : executionStatus.value)
const error = ref('')
const statusError = ref(''), recordsError = ref(''), imageError = ref('')
const syncedAt = ref<number>(), clock = ref(performance.now())
const clockTimer = setInterval(() => { clock.value = performance.now() }, 250)
const elapsed = computed(() => syncedAt.value == null ? Infinity : Math.max(0, clock.value - syncedAt.value))
const stale = computed(() => !!statusError.value || elapsed.value >= 3000)
function blocked(action: string) {
  const media = ['snapshot','lighting-test','video/start','video/stop'].includes(action)
  const state = media ? snapshot.value : controlSnapshot.value
  if (!media && !['stop','disarm'].includes(action) && snapshot.value?.cooperation && !['idle','aborted','cancelled','deployment_verified','recovery_verified'].includes(snapshot.value.cooperation.state)) return '当前设备已被接力任务占用，可点击“停车 / 取消路线”结束任务，或使用接力控制'
  return controlBlockReason(statusError.value ? undefined : state, elapsed.value, action)
}
const notice = ref('')
const pendingActions = ref(0)
const busy = computed(() => pendingActions.value > 0)
const pwm = ref(70)
const bindingCode = ref('')
const steps = ref<RouteStep[]>([{action: 'forward', value: 30}])
const relayTerminal = ['idle','aborted','cancelled','deployment_verified','recovery_verified']
const routeBlocked = computed(() => {
  if (!useRelay.value) return blocked('deploy')
  const basic = controlBlockReason(snapshot.value, elapsed.value, 'ping')
  if (basic) return basic
  const plan = snapshot.value?.cooperation
  if (plan && !relayTerminal.includes(plan.state)) return plan.state.startsWith('awaiting_') ? '本次接力动作已结束，请先确认阶段完成，再开始下一次' : '接力任务进行中，请使用接力状态中的控制按钮'
  if (snapshot.value?.status?.event_replay_capable !== true) return '主桶固件尚未提供接力所需的事件回执能力'
  if (useDistance.value) {
    if (snapshot.value?.status?.distance_cooperation_capable !== true) return '主桶固件尚未支持距离触发协同'
    if (!Number.isInteger(launchDistance.value) || launchDistance.value<1 || launchDistance.value>500) return '主车先行距离须为1～500整数厘米'
    if (launchDistance.value>steps.value.reduce((sum,s)=>sum+(['forward','backward'].includes(s.action)?s.value:0),0)) return '主车先行距离不能超过主车路线的前进/后退总路径长度'
    if (!validRoute(slaveSteps.value)) return '从桶路线需为1–12段且总预算不超过120秒'
  }
  if (routeSlave.value.online !== true || !routeSlave.value.boot_id) return '从桶离线，请等待主桶上报从桶在线后启动；也可选择仅当前设备'
  for (const status of [snapshot.value?.status, routeSlave.value]) {
    if (status?.quarantined) return '目标已隔离，请先解除隔离'
    if (status?.moving || ['deploying','paused'].includes(status?.task_state ?? status?.deployment_state) || status?.snapshot_busy) return '请等待目标停车、当前路线或快照结束'
  }
  if (snapshot.value?.hold) return '请先松开遥控方向键并等待停车'
  return ''
})
const records = ref<Record<string, any>[]>([])
const allRecords = ref(false)
const videoURL = ref('')
const imageURL = ref('')
let imageId = ''
let alive = true
let poll: ReturnType<typeof setTimeout> | undefined
let renewal: ReturnType<typeof setTimeout> | undefined
let request: AbortController | undefined
const mutations = new Set<AbortController>()
const client = controlId()
let sequence = 0
let hold: {id: string; action: string; code: string; executor: string} | undefined
const labels: Record<string,string> = {pause:'暂停路线',resume:'继续路线',retry:'重试剩余动作',skip:'停车隔离',rejoin:'解除隔离',ping:'链路测试',arm:'启用控制',disarm:'禁用控制',stop:'停车',snapshot:'拍照',reset_encoders:'编码器清零',deploy:'执行路线',forward:'前进',backward:'后退',left:'左转',right:'右转',wait:'等待',queued:'等待设备接收',accepted:'设备已受理',completed:'设备已完成',rejected:'设备拒绝 / 失败',stopped:'已停止',expired:'已过期',cancelled:'已取消'}
const directions = ['forward','left','right','backward']
const routeStates: Record<string, string> = {idle:'待命',deploying:'执行中',paused:'已暂停',skipped:'已停车隔离',deployed:'本阶段动作结束，待核验',failed:'执行失败',cancelled:'已取消',stopped:'已停止'}
const routeProgress = computed(() => {
  if (routeNode.value && (!routeNode.value.task_id || routeNode.value.task_id !== routeStatus.value?.deployment_id)) return 0
  const total = Number(routeStatus.value?.deployment_total) || 0
  const step = Number(routeStatus.value?.deployment_step) || 0
  const progress = Number(routeStatus.value?.step_progress_percent) || 0
  if (routeStatus.value?.deployment_state === 'deployed') return 100
  return total > 0 ? Math.max(0, Math.min(100, (Math.max(0,step-1) + progress/100) / total * 100)) : 0
})
function expandMedia() { endHold(); mediaExpanded.value = !mediaExpanded.value }

async function load() {
  clearTimeout(poll)
  if (!alive || !code.value) return
  request?.abort(); const controller = new AbortController(); request = controller
  const target = code.value
  try {
    const [stateResult, recordsResult] = await Promise.allSettled([
      api<GatewaySnapshot>(`/api/v1/gateway/devices/${encodeURIComponent(target)}`, {signal: controller.signal}).then(value => ({value, receivedAt:performance.now()})),
      api<Record<string, any>[]>(`/api/v1/gateway/records?${allRecords.value ? '' : `code=${encodeURIComponent(target)}&`}limit=20`, {signal: controller.signal}),
    ])
    if (!alive || controller.signal.aborted || target !== code.value) return
    if (recordsResult.status === 'fulfilled') {records.value = recordsResult.value; recordsError.value = ''}
    else recordsError.value = 'App记录读取失败，当前列表可能已过期'
    if (stateResult.status === 'rejected') throw stateResult.reason
    const {value, receivedAt} = stateResult.value
    snapshot.value = value; syncedAt.value = receivedAt; clock.value = performance.now(); statusError.value = ''
    if (!value.online) endHold()
    if (value.snapshot && value.snapshot.image_id !== imageId) {
      try {
        const blob = await snapshotBlob(value.snapshot.image_id, controller.signal)
        if (!alive || controller.signal.aborted || target !== code.value) return
        if (imageURL.value) URL.revokeObjectURL(imageURL.value)
        imageURL.value = URL.createObjectURL(blob); imageId = value.snapshot.image_id; imageError.value = ''
      } catch { if (!controller.signal.aborted) imageError.value = '快照读取失败，请稍后重试；设备状态仍会继续更新' }
    }
  } catch (exception) {
    if (alive && !controller.signal.aborted) {statusError.value = exception instanceof Error ? exception.message : '状态读取失败'; endHold()}
  } finally {
    if (alive && request === controller) poll = setTimeout(() => void load(), 1000)
  }
}
async function mutate(path: string, body: unknown, method = 'POST', keepalive = false) {
  const controller = new AbortController(); if (!keepalive) mutations.add(controller)
  try { return await api<any>(path, {method, body: JSON.stringify(body), signal: controller.signal, keepalive}) }
  finally { mutations.delete(controller) }
}
async function send(action: string, extra = {}, target = code.value) {
  if (!target || !alive && action !== 'stop') return
  return mutate(`/api/v1/gateway/devices/${encodeURIComponent(target)}/command`, {action, pwm: pwm.value, client_id: client, request_seq: ++sequence, target_device_code:executor.value || target, ...extra}, 'POST', ['stop', 'disarm'].includes(action))
}
function cancelledTaskNotice(stop?: StopRequest) {
  const prefix = '未完成接力任务已取消，占用已释放。'
  if (stop?.status === 'queued') return `${prefix}停车指令已入队：${stop.command_id}，请核对设备回执及实际停车状态。`
  if (stop?.status === 'partial') return `${prefix}已请求主桶停车；${stop.unavailable_targets.map(item => item.device_code).join('、')}的停车指令未能入队，请现场确认停车。`
  return `${prefix}设备离线或控制链路未就绪，停车指令未能入队，请现场确认停车。`
}
async function command(action: string) {
  if ((busy.value && !['stop', 'disarm'].includes(action)) || !alive) return
  if (!['stop','disarm'].includes(action) && blocked(action)) { error.value = blocked(action); return }
  if (['stop', 'disarm'].includes(action)) { clearTimeout(renewal); hold = undefined }
  if (action === 'deploy' && !validRoute(steps.value)) { error.value = '路线需为1–12段，符合距离/角度/等待范围且总预算不超过120秒'; return }
  const target = code.value
  pendingActions.value++; error.value = ''; notice.value = ''
  try {
    const extra = action === 'deploy' ? {steps: steps.value, task_phase:taskPhase.value} : ['pause','resume','retry','skip','rejoin'].includes(action) ? {task_id:executionStatus.value?.deployment_id} : {}
    const result = await send(action, action === 'snapshot' ? {...extra,target_device_code:code.value} : extra)
    if (alive && target === code.value) {
      if (result.task_cancelled && snapshot.value) snapshot.value = {...snapshot.value, cooperation:result.cooperation}
      notice.value = result.task_cancelled ? cancelledTaskNotice(result.stop_request) : `${labels[action]}已入队：${result.command_id}，以设备回执为准`
      void load()
    }
  } catch (exception) { if (alive) error.value = exception instanceof Error ? exception.message : '下发失败' }
  finally { pendingActions.value-- }
}
async function beginHold(action: string, event: PointerEvent) {
  if (hold || busy.value || blocked(action) || !alive) return
  const target = {id: controlId(), action, code: code.value, executor:executor.value || code.value}; hold = target
  ;(event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId)
  async function renew(phase: 'start' | 'renew') {
    try {
      await send(action, {mode: 'hold', phase, hold_id: target.id, target_device_code:target.executor}, target.code)
      if (alive && hold === target) {
        if (blocked(action)) endHold()
        else renewal = setTimeout(() => void renew('renew'), 250)
      }
    } catch (exception) {
      if (hold === target) { error.value = exception instanceof Error ? exception.message : '遥控失败'; endHold() }
    }
  }
  void renew('start')
}
function endHold() {
  clearTimeout(renewal)
  const target = hold; hold = undefined
  if (target) void send('stop', {mode: 'hold', phase: 'end', hold_id: target.id, target_device_code:target.executor}, target.code).catch(exception => { if (alive) error.value = exception instanceof Error ? exception.message : '停车请求失败' })
}
async function jog(value:Record<string,unknown>) {
  const stopping=value.direction==='stop'
  if (!alive || !code.value || stale.value || busy.value && !stopping) return
  endHold();pendingActions.value++;error.value='';notice.value=''
  try {
    await send('jog',value)
    notice.value='点动请求已受理，请等待设备回执；原路线保持暂停'
    void load()
  } catch(exception) {if(alive)error.value=exception instanceof Error ? exception.message : '点动请求失败'}
  finally {pendingActions.value--}
}
async function cooperation(action:'start'|'control', value:Record<string,unknown>) {
  const stopping = action === 'control' && value.action === 'stop'
  if (!alive || !code.value || !stopping && (busy.value || stale.value)) return
  endHold();pendingActions.value++;error.value='';notice.value=''
  const target=code.value
  try {
    const result = await mutate(`/api/v1/gateway/devices/${encodeURIComponent(target)}/cooperation/${action}`,value)
    if (alive && target === code.value) {
      if (stopping && snapshot.value) snapshot.value = {...snapshot.value, cooperation:result}
      notice.value=stopping ? cancelledTaskNotice(result.stop_request) : '接力操作已受理，请核对设备回执与实际状态'
      void load()
    }
  } catch(exception) {if(alive)error.value=exception instanceof Error ? exception.message : '接力操作失败'}
  finally {pendingActions.value--}
}
async function runRoute() {
  if (busy.value || !alive) return
  if (!validRoute(steps.value)) {error.value='路线需为1–12段，且总预算不超过120秒';return}
  if (routeBlocked.value) {error.value=routeBlocked.value;return}
  if (!useRelay.value) return command('deploy')
  return cooperation('start', {task_phase:taskPhase.value,
    ...(useDistance.value ? {execution_mode:'distance',launch_distance_cm:launchDistance.value} : {}),
    nodes:[code.value,routeSlave.value.device_code].map((target,index) => ({
      target_device_code:target, pwm:pwm.value, steps:(useDistance.value && index===1 ? slaveSteps.value : steps.value).map(step => ({...step})),
    }))})
}
async function utility(action: 'lighting-test' | 'binding-code' | 'video/start' | 'video/stop') {
  if (busy.value || !code.value || !alive) return
  if (!['binding-code','video/stop'].includes(action) && blocked(action)) {error.value = blocked(action); return}
  const target = code.value
  pendingActions.value++; error.value = ''; notice.value = ''
  try {
    await mutate(`/api/v1/gateway/devices/${encodeURIComponent(target)}/${action}`, action === 'binding-code' ? {binding_code: bindingCode.value} : {}, action === 'binding-code' ? 'PUT' : 'POST')
    if (!alive || code.value !== target) return
    if (action === 'binding-code') { bindingCode.value = ''; notice.value = '绑定码已保存，仅显示此次输入，不会从服务器读回' }
    if (action === 'video/start') {
      await mutate(`/api/v1/gateway/devices/${encodeURIComponent(target)}/video-session`, {})
      if (alive && code.value === target) videoURL.value = `/video/stream?device_code=${encodeURIComponent(target)}&t=${Date.now()}`
    } else if (action === 'video/stop') videoURL.value = ''
    void load()
  } catch (exception) { if (alive) error.value = exception instanceof Error ? exception.message : '操作失败' }
  finally { pendingActions.value-- }
}
function openRegistration() { endHold(); registrationOpen.value = true }
async function registered(device: Device) {
  registrationOpen.value = false; code.value = device.device_code
  await nextTick()
  if (alive && code.value === device.device_code) notice.value = `设备 ${device.device_code} 已登记。请配置固件接入8082，通信后再启用控制；App绑定码可在下方设置。`
}
watch(devices, values => {
  if (values.some(device => device.device_code === code.value)) return
  const requested = routeQuery.value.get('device')
  code.value = values.find(device => device.device_code === requested)?.device_code || values[0]?.device_code || ''
}, {immediate: true})
watch(routeQuery, query => {
  const requested = query.get('device')
  if (requested && devices.value.some(device => device.device_code === requested)) code.value = requested
}, {immediate: true})
watch(code, () => {
  endHold(); request?.abort(); clearTimeout(poll); snapshot.value = undefined; records.value = []; videoURL.value = ''
  executor.value=code.value
  routeScope.value='auto'
  launchDistance.value=20
  if (imageURL.value) URL.revokeObjectURL(imageURL.value)
  imageURL.value = ''; imageId = ''; error.value = ''; notice.value = ''; bindingCode.value = ''
  syncedAt.value = undefined; statusError.value = ''; recordsError.value = ''; imageError.value = ''
  if (code.value) { const query = new URLSearchParams(routeQuery.value); query.set('device', code.value); navigate(`/gateway-console?${query}`, true) }
  void load()
}, {immediate: true})
watch(executor, () => endHold())
watch(stale, value => { if (value) endHold() })
window.addEventListener('blur', endHold)
window.addEventListener('beforeunload', endHold)
function hidden() { if (document.hidden) endHold() }
document.addEventListener('visibilitychange', hidden)
onUnmounted(() => {
  endHold(); alive = false; clearInterval(clockTimer); clearTimeout(poll); clearTimeout(renewal); request?.abort()
  for (const controller of mutations) controller.abort()
  if (imageURL.value) URL.revokeObjectURL(imageURL.value)
  window.removeEventListener('blur', endHold); window.removeEventListener('beforeunload', endHold); document.removeEventListener('visibilitychange', hidden)
})
</script>
<template>
  <div class="device-console">
    <header v-if="!embedded" class="page-heading"><div><p class="eyebrow">现场观察 · 设备控制</p><h1>设备联调</h1><p class="muted">查看现场画面，控制设备并核对执行回执。</p></div></header>
    <div v-if="statusError || recordsError || imageError || error || notice" class="console-alerts">
      <ElAlert v-if="statusError" :title="`状态读取失败：${statusError}。普通控制已暂停，请刷新后重试。`" type="error" :closable="false" />
      <ElAlert v-if="recordsError" :title="recordsError" type="warning" :closable="false" />
      <ElAlert v-if="imageError" :title="imageError" type="warning" :closable="false" />
      <ElAlert v-if="error" :title="error" type="error" :closable="false" />
      <ElAlert v-if="notice" :title="notice" type="success" :closable="false" />
    </div>
    <section class="device-overview" aria-label="当前联调设备">
      <div class="device-toolbar">
        <div class="device-selector"><span class="device-symbol"><UiIcon name="devices" :size="24" /></span><label><span>当前设备</span><select v-model="code" :disabled="busy" aria-label="联调目标设备"><option value="">请选择已登记设备</option><option v-for="device in devices" :key="device.id" :value="device.device_code">{{ device.device_code }} · {{ device.name }}</option></select></label></div>
        <div class="device-toolbar-actions"><ElButton :disabled="!code" @click="load"><UiIcon name="refresh" :size="15" />刷新状态</ElButton><ElButton :disabled="busy" @click="openRegistration">登记设备</ElButton><ElButton @click="navigate(code ? `/port-debug?device=${encodeURIComponent(code)}&scope=device` : '/port-debug')"><UiIcon name="terminal" :size="15" />消息链路</ElButton><ElButton link @click="navigate('/devices')">设备管理<UiIcon name="arrow" :size="14" /></ElButton></div>
      </div>
      <div class="device-meta"><span class="connection-pill" :class="{'is-online':!stale && snapshot?.online, 'is-waiting':!!code && stale}"><i />{{ !code ? '未选择设备' : stale ? '状态待同步' : snapshot?.online ? '设备在线' : '设备离线' }}</span><span>{{ selectedDevice?.device_type === 'master_cone' ? '主锥桶' : selectedDevice?.device_type === 'triangle' ? '智能三角牌' : '设备未选择' }}</span><span>最近通信 {{ snapshot?.age_s == null ? '暂无记录' : `${(snapshot.age_s + elapsed / 1000).toFixed(1)} 秒前` }}</span><span class="poll-caption">每秒同步 · 事件确认 {{ snapshot?.event_ack ?? 0 }}</span></div>
      <p v-if="!devices.length" class="device-empty">暂无可联调设备。请登记设备，或在设备管理中启用已登记的主锥桶、三角牌。</p>
      <dl class="device-metrics">
        <div><dt><UiIcon name="power" :size="14" />控制状态</dt><dd>{{ stale ? '待同步' : snapshot?.status?.armed ? '已启用' : '已禁用' }}<span>{{ stale ? '等待设备状态' : snapshot?.status?.armed ? '可核对遥控条件' : '启用后可遥控' }}</span></dd></div>
        <div><dt><UiIcon name="arrow" :size="14" />当前动作</dt><dd>{{ stale ? '—' : labels[snapshot?.status?.action] || snapshot?.status?.action || '未上报' }}<span>{{ stale ? '等待设备状态' : snapshot?.status?.moving ? '设备运动中' : '以设备回报为准' }}</span></dd></div>
        <div><dt><UiIcon name="shield" :size="14" />设备电量</dt><dd>{{ stale || snapshot?.status?.battery == null ? '—' : `${snapshot.status.battery}%` }}<span>{{ snapshot?.status?.battery == null ? '设备尚未上报' : '最近上报电量' }}</span></dd></div>
        <div><dt><UiIcon name="location" :size="14" />定位与编码器</dt><dd class="position-value">{{ stale ? '待同步' : snapshot?.status?.location ? '定位有效' : '暂未定位' }}<span>{{ stale ? '— / —' : `${snapshot?.status?.e1 ?? '—'} / ${snapshot?.status?.e2 ?? '—'}` }}</span></dd></div>
      </dl>
    </section>

    <div class="console-workbench" :class="{'media-expanded':mediaExpanded}">
      <GatewayMediaPanel :snapshot="snapshot" :video-url="videoURL" :image-url="imageURL" :busy="busy" :device-selected="!!code" :expanded="mediaExpanded" :stale="stale || !snapshot?.online" :start-blocked="blocked('video/start')" :capture-blocked="blocked('snapshot')" :lighting-blocked="blocked('lighting-test')" @action="utility" @capture="command('snapshot')" @expand="expandMedia" @interaction="endHold" />
      <section class="control-panel panel" aria-labelledby="control-heading">
        <header class="console-section-heading"><div><p class="section-kicker">REMOTE CONTROL</p><h2 id="control-heading">设备遥控</h2></div><UiIcon name="settings" :size="20" /></header>
        <label class="executor-selector"><span>实际执行目标</span><select v-model="executor" :disabled="busy"><option :value="code">{{ code }} · {{ selectedDevice?.device_type === 'triangle' ? '三角架' : '主锥桶' }}</option><option v-for="slave in snapshot?.status?.slaves || []" :key="slave.device_code" :value="slave.device_code" :disabled="!slave.online">{{ slave.device_code }} · 从锥桶 · {{ slave.online ? '在线' : '离线' }}</option></select></label>
        <p class="target-caption">{{ executor && executor !== code ? '经主桶转发，从桶仅支持路线与任务控制' : selectedDevice?.device_type === 'triangle' ? '三角架独立控制，不参与主从协同' : '主桶直接执行 · 摄像头与灯带自检属于主桶' }}</p>
        <div class="control-readiness" :class="{'is-ready':!blocked('forward')}"><i />{{ !blocked('forward') ? '遥控就绪 · 按住方向键移动' : stale ? '等待状态同步' : !snapshot?.online ? '等待设备接入' : executionStatus?.armed ? '遥控条件暂未就绪' : '设备已禁用控制' }}</div>
        <div class="control-power"><ElButton type="primary" :disabled="!code || busy || !!blocked('arm')" :title="blocked('arm')" @click="command('arm')"><UiIcon name="power" :size="15" />启用控制</ElButton><ElButton :disabled="!code" title="请求禁用控制，以设备回执为准" @click="command('disarm')">禁用控制</ElButton></div>
        <div class="direction-pad" aria-label="按住遥控方向键">
          <button v-for="action in directions" :key="action" class="hold-button" :class="`direction-${action}`" :disabled="!code || !!blocked(action) || busy" :title="blocked(action)" :aria-label="`按住${labels[action]}`" @pointerdown.prevent="beginHold(action,$event)" @pointerup="endHold" @pointercancel="endHold" @lostpointercapture="endHold"><UiIcon name="arrow" :size="23" /><span>{{ labels[action] }}</span></button>
          <button class="pad-stop" type="button" :disabled="!code" aria-label="停车并取消路线" @click="command('stop')"><UiIcon name="stop" :size="22" /><span>停车</span></button>
        </div>
        <p class="hold-caption">按住移动 · 松开停止</p>
        <label class="pwm-field"><span>电机 PWM<small>45–140</small></span><input v-model.number="pwm" type="number" min="45" max="140" aria-label="电机PWM"></label>
        <ElButton class="emergency-stop" type="danger" :disabled="!code" @click="command('stop')"><UiIcon name="stop" :size="16" />停车 / 取消路线</ElButton>
        <div class="control-tools"><ElButton :disabled="!code || busy || !!blocked('ping')" :title="blocked('ping')" @click="command('ping')">链路测试</ElButton><ElButton :disabled="!code || busy || !!blocked('reset_encoders')" :title="blocked('reset_encoders')" @click="command('reset_encoders')">编码器清零</ElButton></div>
        <div v-if="snapshot?.status?.pause_capable && selectedDevice?.device_type === 'master_cone'" class="task-control-strip"><ElButton v-for="action in ['pause','resume','retry','rejoin']" :key="action" :disabled="!code || busy || !!blocked(action)" :title="blocked(action)" @click="command(action)">{{ labels[action] }}</ElButton></div>
        <p v-if="blocked('forward')" class="control-hint" role="status">{{ blocked('forward') }}</p>
        <details class="control-notes"><summary>遥控与停车说明</summary><p>按住后持续续期，松开、页面失焦或状态同步超时会请求停车。“停车 / 取消路线”会取消未完成的接力任务并释放占用，设备离线时也可取消。停车指令能否送达及实际停车结果需核对设备回执。</p></details>
      </section>
    </div>

    <GatewayCooperationPanel :snapshot="snapshot" :busy="busy" :stale="stale || !snapshot?.online" @control="cooperation('control',$event)" @jog="jog($event)" @interaction="endHold" />

    <div class="console-secondary">
      <section class="panel route-panel" aria-labelledby="route-heading">
        <header class="console-section-heading"><div><p class="section-kicker">ROUTE PLANNER</p><h2 id="route-heading">自定义路线</h2></div><span class="subtle-badge">{{ steps.length }} / 12 段</span></header>
        <div class="route-steps"><div v-for="(step,index) in steps" :key="index" class="route-step"><span class="step-number">{{ String(index+1).padStart(2,'0') }}</span><select v-model="step.action" :aria-label="`第${index+1}段动作`"><option v-for="action in ['forward','backward','left','right','wait']" :key="action" :value="action">{{ labels[action] }}</option></select><div class="step-value"><input v-model.number="step.value" type="number" :aria-label="`第${index+1}段数值`"><span>{{ step.action === 'wait' ? '毫秒' : ['left','right'].includes(step.action) ? '度' : '厘米' }}</span></div><button type="button" class="remove-step" :disabled="steps.length === 1" :aria-label="`移除第${index+1}段`" @click="steps.splice(index,1)">×</button></div></div>
        <div class="route-config"><label v-if="routeSlave && executor === code" class="route-phase">执行范围 <select v-model="routeScope" :disabled="busy" aria-label="路线执行范围"><option value="auto">{{ snapshot?.status?.distance_cooperation_capable ? '距离触发协同（默认）' : '主从顺序接力（默认）' }}</option><option v-if="snapshot?.status?.distance_cooperation_capable" value="sequential">主从顺序接力</option><option value="single">仅当前设备</option></select></label><label class="route-phase">路线阶段 <select v-model="taskPhase" :disabled="busy"><option value="deployment">布设</option><option value="recovery">回收</option></select></label><label v-if="useDistance" class="route-phase">主车先行距离 <input v-model.number="launchDistance" type="number" min="1" max="500" :disabled="busy" aria-label="主车先行距离（厘米）">厘米</label></div>
        <p class="route-scope-hint">{{ useDistance ? `${code} 先行 ${launchDistance} 厘米后，由主桶本地启动 ${routeSlave.device_code}；两车各自完成路线。该距离是编码器路径里程，不是实测车距。` : useRelay ? `${code} 完成全部路线并停车 → ${routeSlave.device_code} 自动执行相同路线。云端自动完成启用准备，无需逐台操作。` : `本次仅向 ${executor || code || '当前设备'} 下发路线。` }}</p>
        <section v-if="useDistance" class="slave-route-editor"><h3>从桶路线 · {{ routeSlave.device_code }}</h3><div class="route-steps"><div v-for="(step,index) in slaveSteps" :key="index" class="route-step"><span class="step-number">{{ index+1 }}</span><select v-model="step.action" :aria-label="`从桶第${index+1}段动作`"><option v-for="action in ['forward','backward','left','right','wait']" :key="action" :value="action">{{ labels[action] }}</option></select><div class="step-value"><input v-model.number="step.value" type="number" :aria-label="`从桶第${index+1}段数值`"><span>{{ step.action==='wait'?'毫秒':['left','right'].includes(step.action)?'度':'厘米' }}</span></div><button type="button" class="remove-step" :disabled="slaveSteps.length===1" :aria-label="`移除从桶第${index+1}段`" @click="slaveSteps.splice(index,1)">×</button></div></div><div class="route-footer"><ElButton :disabled="slaveSteps.length>=12" @click="slaveSteps.push({action:'wait',value:500})">＋ 添加从桶路线段</ElButton><span>从桶预算 {{ (routeBudget(slaveSteps)/1000).toFixed(1) }} / 120 秒</span></div></section>
        <p v-if="useRelay && routeBlocked" class="route-block-reason" role="status">{{ routeBlocked }}</p>
        <div class="route-footer"><ElButton :disabled="steps.length >= 12" @click="steps.push({action:'wait',value:500})">＋ 添加路线段</ElButton><span>主桶/当前目标预算 <strong>{{ (routeBudget(steps) / 1000).toFixed(1) }}</strong> / 120 秒</span><ElButton type="primary" :disabled="busy || !code || !!routeBlocked || !validRoute(steps)" :title="routeBlocked" @click="runRoute">{{ useDistance ? '启动距离协同' : useRelay ? '启动主从接力' : '下发完整路线（单车）' }}</ElButton></div>
        <div class="route-progress"><div><span>{{ routeNode ? `${routeNode.target_device_code} · ` : '' }}{{ stale ? '执行状态待同步' : routeNode && (!routeNode.task_id || routeNode.task_id !== routeStatus?.deployment_id) ? '等待当前目标接收路线' : routeStates[routeStatus?.deployment_state] || routeStatus?.deployment_state || '尚无执行状态' }}</span><span>{{ routeStatus?.deployment_step ?? 0 }} / {{ routeStatus?.deployment_total ?? 0 }} 段</span></div><div class="progress-track"><span :style="{width:`${stale ? 0 : routeProgress}%`}" /></div></div>
        <details class="route-notes"><summary>路线范围与执行说明</summary><p>直行 1–500 厘米，转向 1–180 度，等待 100–10000 毫秒；最多12段，总预算120秒。路线在目标设备本地执行。新固件支持暂停续跑；停车或禁用会取消路线，不能继续。</p></details>
      </section>
      <section class="panel ownership-panel" aria-labelledby="ownership-heading">
        <header class="console-section-heading"><div><p class="section-kicker">DEVICE OWNERSHIP</p><h2 id="ownership-heading">App 与设备绑定</h2></div><UiIcon name="users" :size="21" /></header>
        <div class="ownership-state" :class="{'is-bound':!stale && snapshot?.binding?.status === 'bound'}"><span class="ownership-icon"><UiIcon :name="!stale && snapshot?.binding?.status === 'bound' ? 'check' : 'users'" :size="21" /></span><div><strong>{{ stale || !snapshot?.binding ? '等待状态同步' : snapshot.binding.status === 'bound' ? '云端已绑定' : '云端尚未绑定' }}</strong><span>{{ !stale && snapshot?.binding?.status === 'bound' ? `App 用户 #${snapshot.binding.user_id} · 记录 #${snapshot.binding.binding_id}` : 'App 验证身份与绑定码后自动绑定' }}</span></div></div>
        <div class="ownership-detail"><span>设备确认</span><strong>{{ stale || !snapshot?.binding ? '待同步' : snapshot?.status?.event_replay_capable ? '本版固件仅上传绑定码，不回报绑定确认' : snapshot.binding.device_acknowledged ? '已回报确认' : '等待设备回报' }}</strong></div>
        <div class="ownership-detail"><span>绑定码</span><strong>{{ stale || snapshot?.binding_code_configured === undefined ? '待同步' : snapshot.binding_code_configured ? '已配置' : '尚未配置' }}</strong></div>
        <ElButton class="binding-manage" @click="navigate('/device-bindings')">管理用户绑定<UiIcon name="arrow" :size="15" /></ElButton>
        <details class="binding-settings"><summary>设置 / 更换绑定码</summary><form class="binding-form" @submit.prevent="utility('binding-code')"><input v-model="bindingCode" type="password" maxlength="128" autocomplete="new-password" placeholder="输入新的设备绑定码" aria-label="设备绑定码"><ElButton native-type="submit" :disabled="busy || !code || !bindingCode">保存</ElButton></form><p>首次有效设备上报会自动保存绑定码哈希；普通上报不会覆盖已有配置。App使用相同绑定码连接。</p></details>
      </section>
    </div>

    <section class="panel evidence-panel" aria-labelledby="evidence-heading">
      <header class="evidence-heading"><div><p class="section-kicker">ACTIVITY & RECEIPTS</p><h2 id="evidence-heading">执行与上报记录</h2></div><div class="evidence-tabs" role="group" aria-label="记录类型"><button type="button" :class="{active:recordTab === 'commands'}" :aria-pressed="recordTab === 'commands'" @click="recordTab = 'commands'">设备指令与回执 <span>{{ snapshot?.history?.length ?? 0 }}</span></button><button type="button" :class="{active:recordTab === 'app'}" :aria-pressed="recordTab === 'app'" @click="recordTab = 'app'">App上传记录 <span>{{ records.length }}</span></button></div></header>
      <template v-if="recordTab === 'commands'"><ElTable :max-height="460" :data="snapshot?.history || []" empty-text="暂无实际指令，执行链路测试或操作设备后可在此核对回执"><ElTableColumn label="执行目标" min-width="155"><template #default="{row}">{{ row.target_device_code || code }}</template></ElTableColumn><ElTableColumn label="动作" width="130"><template #default="{row}">{{ labels[row.action] || row.action }}</template></ElTableColumn><ElTableColumn label="状态" min-width="140"><template #default="{row}"><span class="receipt-status" :class="`receipt-${row.status}`">{{ labels[row.status] || row.status }}</span></template></ElTableColumn><ElTableColumn prop="command_id" label="指令ID" min-width="245" /><ElTableColumn label="设备回执" min-width="260"><template #default="{row}"><div v-for="receipt in row.receipts" :key="`${receipt.status}-${receipt.at}`">{{ labels[receipt.status] || receipt.status }} · {{ receipt.reason }} · {{ formatTime(receipt.at) }}</div></template></ElTableColumn></ElTable></template>
      <template v-else><label class="all-records"><input v-model="allRecords" type="checkbox" @change="load"> 查看所有设备记录及用户反馈</label><ElTable :max-height="460" :data="records" empty-text="尚未收到App上传记录"><ElTableColumn prop="id" label="记录ID" min-width="160" /><ElTableColumn prop="kind" label="类型" width="110" /><ElTableColumn prop="lane" label="车道" width="75" /><ElTableColumn prop="deviceResult" label="设备结果声明" min-width="130" /><ElTableColumn prop="verifyResult" label="用户核验" min-width="100" /><ElTableColumn label="信息 / 反馈" min-width="180"><template #default="{row}">{{ row.content || row.message || row.taskName || '' }}</template></ElTableColumn><ElTableColumn label="候选事件" width="140"><template #default="{row}"><ElButton v-if="row.eventId" link @click="navigate(`/events/${row.eventId}`)">复核事件 {{ row.eventId }}</ElButton><span v-else>—</span></template></ElTableColumn></ElTable><p class="evidence-note">App上传结果为客户端声明，请与设备回执核对。快照候选事件需在事件管理复核发布。</p></template>
    </section>
    <details class="raw-state"><summary><UiIcon name="terminal" :size="15" />原始设备状态<span>展开查看完整上报字段</span></summary><pre>{{ JSON.stringify(snapshot?.status, null, 2) || '等待设备上报' }}</pre></details>
    <ElDialog v-model="registrationOpen" title="登记联调设备" width="min(92vw, 480px)" destroy-on-close :close-on-click-modal="!registering" :close-on-press-escape="!registering" :show-close="!registering"><DeviceRegistration v-if="registrationOpen" gateway @saving="registering = $event" @created="registered" /></ElDialog>
  </div>
</template>
<style scoped src="./gateway-console.css"></style>
