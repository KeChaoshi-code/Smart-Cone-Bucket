<script setup lang="ts">
import EventMapLegend from '../components/EventMapLegend.vue'
import UiIcon from '../components/UiIcon.vue'
import { computed, ref } from 'vue'
import { ElCheckbox, ElCheckboxGroup, ElDrawer } from 'element-plus'
import MapTracks from '../components/MapTracks.vue'
import RiskMap from '../components/RiskMap.vue'
import MapSearch from '../components/MapSearch.vue'
import { withinArea } from '../map/search-area'
import type { SearchArea } from '../map/search-area'
import EventDetail from '../components/EventDetail.vue'
import { data } from '../services/data'
import { formatTime, label } from '../services/labels'
import { taskLabels } from '../services/triangle'
import type { Marker } from '../map/adapter'
import type { MapGeometry } from '../map/geometry'
import { coneStates } from '../services/cones'
import { alarmMarkers, alarmLocation } from '../services/map-alarms'
import { alarmLabels } from '../services/history'
import { navigate } from '../router'
const area = ref<SearchArea>(), focus = ref<Marker>()
function changeArea(value?: SearchArea) { area.value=value; focus.value=undefined; selected.value=undefined }
function locate(marker: Marker) { showEvents.value=true; focus.value={...marker} }
const activeEvents = computed(() => data.events.filter(e=>!['closed','invalid'].includes(e.event_status)))
const showAlarms = ref(true)
const alarm = computed(() => selected.value?.kind === 'alarm' ? data.alarms.find(a => a.id === selected.value?.id) : undefined)
const alarmPosition = computed(() => alarm.value ? alarmLocation(alarm.value, data.statuses, data.events) : undefined)
const showCones = ref(true)
const showRegions = ref(true)
const deviceLayers=ref(['triangle','master_cone','slave_cone'])
const trackShapes=ref<MapGeometry[]>([])
const showTasks = ref(true); const showEvents = ref(true); const showDevices = ref(true); const selected = ref<Marker>()
const markers = computed<Marker[]>(() => {
  const result: Marker[] = []
  if (showEvents.value) for (const e of data.events) if (!['closed','invalid'].includes(e.event_status)) result.push({ id: e.id, label: e.title, eventType: e.event_type, position: e.location.coordinates, kind: 'event', status: label(e.event_status) })
  if (showDevices.value) for (const d of data.devices.filter(d=>deviceLayers.value.includes(d.device_type))) {
    const position = data.statuses.get(d.id)?.current_position
    if (position) result.push({ id: d.id, label: d.name, position: position.coordinates, kind: d.device_type, status: d.enabled ? label(data.statuses.get(d.id)?.work_status) : '已停用 · 最后位置' })
  }
  if (showTasks.value) for (const task of data.tasks) if (!['completed','rejected','aborted','failed'].includes(task.task_status)) {
    result.push({ id: task.id, label: `${task.task_code} · 目标`, position: task.target_position.coordinates, kind: 'task_target', status: taskLabels[task.task_status] || task.task_status })
    if (task.actual_position) result.push({ id: task.id, label: `${task.task_code} · 实际`, position: task.actual_position.coordinates, kind: 'task_actual', status: taskLabels[task.task_status] || task.task_status })
  }
  if (showCones.value) for (const operation of data.operations) if (!['completed','failed','aborted'].includes(operation.operation_status)) {
    for (const member of operation.members) if (member.parked_position) result.push({ id: member.id, kind: 'cone_parked', label: `${operation.name} · 驻车确认点 ${member.sequence_no}`, position: member.parked_position.coordinates, status: coneStates[member.device_operation_status] || member.device_operation_status })
  }
  if (showAlarms.value) result.push(...alarmMarkers(data.alarms, data.statuses, data.events))
  return result.filter(marker => withinArea(marker.position, area.value))
})
const geometries = computed<MapGeometry[]>(() => [...trackShapes.value, ...(showRegions.value ? data.operations.filter(operation => !['completed','failed','aborted'].includes(operation.operation_status) && operation.actual_geometry).map(operation => ({ id: `cone-${operation.id}-actual`, label: operation.name, kind: 'actual' as const, geometry: operation.actual_geometry! })) : [])])
const parked = computed(() => selected.value?.kind === 'cone_parked' ? data.operations.flatMap(operation => operation.members).find(member => member.id === selected.value!.id) : undefined)
const task = computed(() => data.tasks.find(t => t.id === selected.value?.id))
const device = computed(() => data.devices.find(d => d.id === selected.value?.id))
const status = computed(() => selected.value ? data.statuses.get(selected.value.id) : undefined)
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">现场空间信息</p><h1>道路风险地图</h1><p class="muted">查看未结束事件与已有位置上报的警示设备。</p></div><span class="status-caption">{{ markers.length }} 个业务标记 · WGS84</span></section>
  <section class="panel map-panel"><MapSearch :events="activeEvents" :area="area" @area="changeArea" @focus="locate" @reset="changeArea()" /><div class="map-toolbar"><div><ElCheckbox v-model="showAlarms">待处理告警</ElCheckbox><ElCheckbox v-model="showTasks">三角牌任务</ElCheckbox><ElCheckbox v-model="showCones">已驻车锥桶</ElCheckbox><ElCheckbox v-model="showRegions">实际作业区域</ElCheckbox><ElCheckbox v-model="showEvents">道路事件</ElCheckbox><ElCheckbox v-model="showDevices">设备实时位置</ElCheckbox><ElCheckboxGroup v-if="showDevices" v-model="deviceLayers" class="device-layer-options"><ElCheckbox v-for="kind in ['triangle','master_cone','slave_cone']" :key="kind" :value="kind">{{ label(kind) }}</ElCheckbox></ElCheckboxGroup></div><span class="muted">拖动平移 · 滚轮缩放 · 同点标记用引线连接真实坐标</span></div><MapTracks @change="trackShapes=$event" /><RiskMap :markers="markers" :geometries="geometries" :focus="focus" :area="area" @select="selected = $event; focus={...$event}" />
    <div class="map-legend"><span><i class="geometry-key track"></i>主锥桶实际轨迹（虚线）</span><span><i class="geometry-key history"></i>设备历史轨迹（点划线）</span><span><i class="dot danger"></i>待处理告警</span><span><UiIcon name="parked" :size="20" />锥桶驻车确认点</span><span><i class="geometry-key"></i>锥桶实际区域</span><span><UiIcon name="target" :size="20" />任务目标</span><span><UiIcon name="actual" :size="20" />任务实际点</span><EventMapLegend /><span><b class="legend-symbol triangle"><UiIcon name="devices" :size="19" /></b>三角警示牌</span><span><b class="legend-symbol master_cone">M</b>主锥桶</span><span><b class="legend-symbol slave_cone">S</b>从锥桶</span><span v-if="!markers.length" class="muted">创建事件或设备上报位置后，即可在地图中查看</span></div></section>
  <ElDrawer :model-value="selected !== undefined" title="地图对象详情" size="min(95vw, 520px)" @close="selected = undefined"><template v-if="alarm"><h2>{{ alarm.title }}</h2><p>{{ label(alarm.severity) }}风险 · {{ alarmLabels[alarm.status] }}</p><p>{{ data.devices.find(d=>d.id===alarm?.device_id)?.name || alarm.device_id }}</p><p>位置来源：{{ alarmPosition?.source }}</p><p>位置采样：{{ formatTime(alarmPosition?.recordedAt) }}</p><p class="muted">地图显示设备最后上报位置或关联事件位置，不代表告警发生时的采样位置。</p><a href="/alarms" @click.prevent="navigate('/alarms')">进入告警中心 →</a></template><EventDetail v-else-if="selected?.kind === 'event'" :id="selected.id" /><template v-else-if="selected?.kind.startsWith('task_') && task"><h2>{{ task.task_code }}</h2><p>{{ taskLabels[task.task_status] || task.task_status }}</p><p>目标点：{{ task.target_position.coordinates.join(', ') }}</p><p>任务实际点：{{ task.actual_position?.coordinates.join(', ') || '尚未确认' }}</p><p>位置偏差：{{ task.position_error_m == null ? '暂无记录' : `${task.position_error_m.toFixed(2)} 米` }}</p></template><template v-else-if="parked"><h2>现场驻车确认点</h2><p>{{ data.devices.find(item => item.id === parked?.device_id)?.device_code }}</p><p>跟随顺序：{{ parked.sequence_no }}</p><p>成员状态：{{ coneStates[parked.device_operation_status] }}</p><p>驻车位置：{{ parked.parked_position?.coordinates.join(', ') }}</p><p>确认时间：{{ formatTime(parked.parked_at) }}</p><p class="muted">这是独立保存的确认点，设备当前位置与此分别展示。</p></template><template v-else-if="selected && !selected.kind.startsWith('task_') && selected.kind !== 'cone_parked' && device"><h2>{{ device.name }}</h2><p class="muted">{{ device.device_code }}</p><dl class="detail-list"><dt>设备类型</dt><dd>{{ label(device.device_type) }}</dd><dt>在线状态</dt><dd>{{ label(status?.online_status) }}</dd><dt>工作状态</dt><dd>{{ label(status?.work_status) }}</dd><dt>电量</dt><dd>{{ status?.battery == null ? '暂无记录' : `${status.battery}%` }}</dd><dt>最后心跳</dt><dd>{{ formatTime(status?.last_heartbeat_at) }}</dd><dt>当前位置</dt><dd>{{ status?.current_position?.coordinates.join(', ') || '暂无记录' }}</dd></dl></template></ElDrawer>
</template>
