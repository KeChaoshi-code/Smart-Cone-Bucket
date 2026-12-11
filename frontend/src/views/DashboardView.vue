<script setup lang="ts">
import EventMapLegend from '../components/EventMapLegend.vue'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElButton, ElCheckbox } from 'element-plus'
import RiskMap from '../components/RiskMap.vue'
import MapSearch from '../components/MapSearch.vue'
import OutcomePanel from '../components/OutcomePanel.vue'
import GatewayReadiness from '../components/GatewayReadiness.vue'
import { session } from '../services/auth'
import WorkspaceNotices from '../components/WorkspaceNotices.vue'
import { locationCoverage, workQueue } from '../services/product-insights'
import { withinArea } from '../map/search-area'
import type { SearchArea } from '../map/search-area'
import UiIcon from '../components/UiIcon.vue'
import { data } from '../services/data'
import { coneStates } from '../services/cones'
import { label, formatTime, metrics } from '../services/labels'
import { alarmLabels } from '../services/history'
import { alarmLocation, alarmMarkers } from '../services/map-alarms'
import { timestampOrder } from '../services/record-order'
import { navigate } from '../router'
import type { Marker } from '../map/adapter'
import type { MapGeometry } from '../map/geometry'
const clock = ref(new Date())
const timer = setInterval(() => { clock.value = new Date() }, 1000)
const showDevices = ref(true), showEvents = ref(true), showAlarms = ref(true)
const selected = ref<Marker>(), focus = ref<Marker>(), fullscreen = ref(false)
const sidebarOpen = ref(!window.matchMedia('(max-width: 760px)').matches)
const area = ref<SearchArea>()
const activeEvents = computed(() => data.events.filter(e => !['closed','invalid'].includes(e.event_status)))
const scopedEvents = computed(() => activeEvents.value.filter(e => withinArea(e.location.coordinates, area.value)))
const queue=computed(()=>workQueue(scopedEvents.value,data.tasks,data.operations,clock.value.getTime()))
const coverage=computed(()=>locationCoverage(data.devices,data.statuses))
function changeArea(value?: SearchArea) { area.value = value; selected.value = undefined; focus.value = undefined }
function inspect(marker: Marker) { showEvents.value = true; selected.value = marker; focus.value = {...marker} }
const mapPanel = ref<HTMLElement>()
let returnFocus: HTMLElement | undefined
const previousOverflow = document.body.style.overflow
watch(fullscreen, async expanded => {
  document.body.style.overflow = expanded ? 'hidden' : previousOverflow
  if (expanded) { returnFocus = document.activeElement as HTMLElement; await nextTick(); mapPanel.value?.querySelector<HTMLButtonElement>('.map-expand-button')?.focus() }
  else if (returnFocus?.isConnected) returnFocus.focus()
})
function escape(event: KeyboardEvent) {
  if (event.key === 'Escape') fullscreen.value = false
  if (!fullscreen.value || event.key !== 'Tab' || !mapPanel.value) return
  const nodes = [...mapPanel.value.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), a[href], [tabindex="0"]')].filter(node => node.offsetParent !== null)
  const first = nodes[0], last = nodes.at(-1)
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
}
onMounted(() => window.addEventListener('keydown', escape))
onUnmounted(() => { clearInterval(timer); window.removeEventListener('keydown', escape); document.body.style.overflow = previousOverflow })
const pending = computed(() => [...data.alarms].filter(a => {
  if (!['open','acknowledged'].includes(a.status)) return false
  if (!area.value) return true
  const point = alarmLocation(a, data.statuses, data.events)?.position
  return !!point && withinArea(point, area.value)
}).sort((a,b) => {
  const ranks: Record<string,number> = {critical:4,high:3,medium:2,low:1}
  return (ranks[b.severity] ?? 0) - (ranks[a.severity] ?? 0) || timestampOrder(b.created_at) - timestampOrder(a.created_at)
}))
const pins = computed(() => alarmMarkers(pending.value, data.statuses, data.events))
const unlocated = computed(() => pending.value.length - pins.value.length)
const highRisk = computed(() => pending.value.filter(a => ['high','critical'].includes(a.severity)).length)
const basic = computed(() => metrics([...data.devices], new Map(data.statuses), [...data.events]))
const cards = computed(() => [basic.value[0]!, basic.value[1]!, basic.value[2]!, basic.value[4]!])
const markers = computed<Marker[]>(() => [
  ...(showDevices.value ? data.devices.flatMap(d => { const point=data.statuses.get(d.id)?.current_position; return point ? [{id:d.id,kind:d.device_type,label:d.name,position:point.coordinates,status:d.enabled?label(data.statuses.get(d.id)?.online_status):'已停用 · 最后位置'}] : [] }) : []),
  ...(showEvents.value ? scopedEvents.value.map(e => ({id:e.id,kind:'event' as const,label:e.title,eventType:e.event_type,position:e.location.coordinates,status:label(e.event_status)})) : []),
  ...(showAlarms.value ? pins.value : []),
].filter(marker => withinArea(marker.position, area.value)))
const geometries = computed<MapGeometry[]>(() => data.operations.filter(o => !['completed','failed','aborted'].includes(o.operation_status) && o.actual_geometry && (!area.value || scopedEvents.value.some(e=>e.id===o.event_id))).map(o => ({id:`cone-${o.id}`,label:o.name,kind:'actual',geometry:o.actual_geometry!})))
const selectedAlarm = computed(() => selected.value?.kind === 'alarm' ? data.alarms.find(a => a.id === selected.value?.id) : undefined)
const selectedLocation = computed(() => selectedAlarm.value ? alarmLocation(selectedAlarm.value,data.statuses,data.events) : undefined)
const selectedMarker = computed(() => markers.value.find(m => m.id === selected.value?.id && m.kind === selected.value?.kind))
const recentEvents = computed(() => [...scopedEvents.value].sort((a,b) => timestampOrder(b.created_at)-timestampOrder(a.created_at)).slice(0,3))
const types = computed(() => ['triangle','master_cone','slave_cone'].map(kind => ({kind,name:label(kind),count:data.devices.filter(d => d.device_type===kind).length})))
const ongoingTasks = computed(() => data.tasks.filter(t => !['completed','rejected','aborted','failed'].includes(t.task_status)).length)
const ongoingCones = computed(() => data.operations.filter(o => !['completed','aborted','failed'].includes(o.operation_status)).length)
function locate(id: number) {
  const marker=pins.value.find(p=>p.id===id)
  if (marker) { showAlarms.value=true; selected.value=marker; focus.value={...marker} }
  else navigate('/alarms')
}
</script>
<template>
  <div class="command-dashboard" :class="{'map-expanded':fullscreen,'sidebar-hidden':!sidebarOpen}">
    <section class="command-heading"><div><p>道路现场 · 实时态势</p><h1>让每一处风险清晰可见</h1></div><button class="mobile-data-toggle" type="button" aria-controls="dashboard-data" :aria-expanded="sidebarOpen" @click="sidebarOpen=!sidebarOpen">{{ sidebarOpen ? '收起数据' : '数据与告警' }}</button><div class="board-clock"><strong>{{ clock.toLocaleTimeString('zh-CN',{hour12:false}) }}</strong><span>{{ clock.toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'}) }}</span></div></section>
    <div class="command-grid">
      <section ref="mapPanel" class="board-map">
        <header class="board-map-header"><div><UiIcon name="map" :size="22" /><h2>道路风险实时地图</h2><span class="map-risk-count">{{ data.updatedAt ? pending.length : '—' }} 项待处理告警</span></div><div class="map-view-actions"><button v-if="!fullscreen" class="desktop-data-toggle" type="button" aria-controls="dashboard-data" @click="sidebarOpen=!sidebarOpen" :aria-expanded="sidebarOpen">{{ sidebarOpen ? '收起侧栏' : '显示侧栏' }}</button><button type="button" class="map-expand-button" @click="fullscreen=!fullscreen" :aria-pressed="fullscreen"><UiIcon name="target" :size="17" />{{ fullscreen ? '退出全屏' : '全屏查看' }}</button></div></header>
        <MapSearch :events="activeEvents" :area="area" @area="changeArea" @focus="inspect" @reset="changeArea()" />
        <div class="board-map-filters"><span class="map-filter-label">地图图层</span><ElCheckbox v-model="showAlarms">告警点</ElCheckbox><ElCheckbox v-model="showEvents">道路事件</ElCheckbox><ElCheckbox v-model="showDevices">设备位置</ElCheckbox><span class="map-interaction-tip">{{ area ? `${area.name} · ${scopedEvents.length} 起未结束事件` : '滚轮 / 双击放大 · 点击事故点查看近景' }}</span></div>
        <div class="board-map-stage"><RiskMap :markers="markers" :geometries="geometries" :focus="focus" :area="area" @select="inspect" />
          <div v-if="!markers.length" class="map-empty-notice"><UiIcon name="location" :size="28" /><strong>{{ data.updatedAt ? '当前范围暂无现场位置' : '正在读取现场数据' }}</strong><span>{{ area ? '当前搜索范围暂无位置记录，可扩大附近范围或返回全部区域。' : '设备上报或标注道路事件后，位置会显示在地图上。' }}</span></div>
          <section v-if="selectedMarker" class="map-inspector"><button class="inspector-close" @click="selected=undefined" aria-label="关闭地图对象详情">×</button><p>{{ selectedAlarm ? '告警详情' : selectedMarker.kind==='event' ? '道路事件' : '现场设备' }}</p><h3>{{ selectedMarker.label }}</h3><template v-if="selectedAlarm"><span class="alarm-severity">{{ label(selectedAlarm.severity) }}风险 · {{ alarmLabels[selectedAlarm.status] }}</span><dl><dt>设备</dt><dd>{{ data.devices.find(d=>d.id===selectedAlarm?.device_id)?.name || selectedAlarm.device_id }}</dd><dt>位置来源</dt><dd>{{ selectedLocation?.source }}</dd><dt>位置时间</dt><dd>{{ formatTime(selectedLocation?.recordedAt) }}</dd><dt>告警时间</dt><dd>{{ formatTime(selectedAlarm.created_at) }}</dd></dl><small>关联位置用于定位，可能为最后上报点。</small><ElButton type="primary" @click="navigate(`/alarms?alarm_id=${selectedAlarm.id}`)">查看告警与处置</ElButton></template><template v-else><p>{{ selectedMarker.status }}</p><p class="inspector-coordinate">{{ selectedMarker.position.map(v=>v.toFixed(6)).join(', ') }}</p><ElButton @click="navigate(`${selectedMarker.kind==='event'?'/events':'/devices'}/${selectedMarker.id}`)">查看详细记录</ElButton></template></section>
        </div>
        <footer class="board-map-legend"><span><i class="dot danger"></i>待处理告警</span><EventMapLegend /><span><i class="dot device-dot"></i>现场设备</span><span><i class="legend-region"></i>实际作业区域</span><small>同点标记以引线区分</small></footer>
      </section>
      <aside id="dashboard-data" class="board-column board-right" tabindex="0" aria-label="风险和运行概况，可上下滚动">
        <WorkspaceNotices />
        <GatewayReadiness v-if="session?.user.role === 'admin'" />
        <section class="board-panel alarm-feed"><header><h2><UiIcon name="alarm" :size="20" />现场告警 <b>{{ data.updatedAt ? pending.length : '—' }}</b></h2><button @click="navigate('/alarms')">全部告警 ↗</button></header><div class="alarm-priority"><span><i class="dot danger"></i>高风险与紧急告警</span><strong>{{ data.updatedAt ? highRisk : '—' }}</strong></div><p v-if="unlocated" class="unlocated-note">{{ unlocated }} 项暂无位置，可进入告警中心查看</p><div class="alarm-feed-list"><button v-for="alarm in pending.slice(0,5)" :key="alarm.id" class="alarm-feed-item" :class="{'is-selected':selectedAlarm?.id===alarm.id}" @click="locate(alarm.id)"><span class="alarm-feed-title"><i class="dot danger"></i><strong>{{ alarm.title }}</strong><em>{{ label(alarm.severity) }}</em></span><span>{{ data.devices.find(d=>d.id===alarm.device_id)?.device_code || `设备 ${alarm.device_id}` }}</span><small>{{ formatTime(alarm.created_at) }} · {{ pins.some(p=>p.id===alarm.id) ? '在地图查看 ↗' : '查看详情 ↗' }}</small></button><div v-if="!pending.length" class="alarm-quiet"><UiIcon name="shield" :size="30" /><strong>{{ data.updatedAt ? '暂无待处理告警' : '等待现场数据' }}</strong><span>持续关注现场设备与道路风险</span></div></div></section>
        <section class="board-panel work-queue"><header><h2><UiIcon name="tasks" :size="19" />{{ area ? '当前范围待办' : '事件与任务待办' }} <b>{{ queue.length }}</b></h2><button @click="navigate('/events')">全部事件 ↗</button></header><button v-for="item in queue.slice(0,5)" :key="item.id" class="work-queue-item" @click="navigate(item.path)"><span><strong>{{ item.title }}</strong><em v-if="item.overdue">已等待24小时</em></span><small>{{ item.reason }} ↗</small></button><p v-if="!queue.length" class="board-empty">{{ data.updatedAt ? '当前暂无事件与任务待办' : '正在读取待办数据' }}</p></section>
        <section class="board-panel overview-panel"><header><h2><UiIcon name="overview" :size="18" />全平台运行概况</h2><button @click="navigate('/devices')">设备管理 ↗</button></header><div class="sidebar-metrics"><article v-for="(card,index) in cards" :key="card.title"><span :title="card.note">{{ card.title }}</span><strong>{{ data.updatedAt ? card.value.toLocaleString() : '—' }}<small>{{ index < 3 ? '台' : '起' }}</small></strong></article></div><button class="coverage-link" @click="navigate('/devices?view=unlocated')">启用设备已有定位 <strong>{{ coverage.located }} / {{ coverage.total }}</strong><span>{{ coverage.missing ? `${coverage.missing} 台暂无位置 ↗` : '查看设备 ↗' }}</span></button><div class="fleet-summary"><span v-for="item in types" :key="item.kind">{{ item.name }}<b>{{ data.updatedAt ? item.count : '—' }}</b></span></div></section>
        <section class="board-panel collaboration-panel"><header><h2><UiIcon name="cones" :size="19" />任务与作业记录</h2></header><button class="mission-row" @click="navigate('/triangle-tasks')"><span>三角牌任务<small>业务任务 · 设备回报</small></span><b>{{ data.updatedAt ? ongoingTasks : '—' }}</b><UiIcon name="arrow" :size="17" /></button><button class="mission-row" @click="navigate('/cone-operations')"><span>锥桶作业<small>业务作业 · 编组回报</small></span><b>{{ data.updatedAt ? ongoingCones : '—' }}</b><UiIcon name="arrow" :size="17" /></button><div class="operation-breakdown"><span v-for="state in ['grouping','ready','active','returning']" :key="state">{{ coneStates[state] }}<b>{{ data.updatedAt ? data.operations.filter(o=>o.operation_status===state).length : '—' }}</b></span></div></section>
        <section class="board-panel recent-events-panel"><header><h2><UiIcon name="events" :size="18" />近期道路事件</h2><button @click="navigate('/events')">事件管理 ↗</button></header><button v-for="event in recentEvents" :key="event.id" class="board-event" @click="navigate(`/events/${event.id}`)"><span><strong>{{ event.title }}</strong><small>{{ event.road_name || label(event.event_type) }}</small></span><em>{{ label(event.event_status) }}</em></button><p v-if="!recentEvents.length" class="board-empty">暂无未结束事件</p></section>
        <OutcomePanel :now="clock.getTime()" />
      </aside>
    </div>
    <p class="board-footnote"><span class="live-dot"></span>{{ data.updatedAt ? `最近同步 ${formatTime(data.updatedAt)}` : '等待读取业务数据' }}<span>现场安全控制由设备本地执行</span></p>
  </div>
</template>
