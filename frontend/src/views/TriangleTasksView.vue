<script setup lang="ts">
import UiIcon from '../components/UiIcon.vue'
import { computed, onUnmounted, reactive, ref, watch } from 'vue'
import { ElAlert, ElButton, ElDialog, ElMessage, ElMessageBox, ElPagination, ElTable, ElTableColumn } from 'element-plus'
import { data, refresh } from '../services/data'
import { api } from '../services/api'
import { session } from '../services/auth'
import { taskActions, taskLabels } from '../services/triangle'
import { route, routeQuery, navigate } from '../router'
import { detailRoute } from '../services/detail-route'
import { queryId } from '../services/navigation'
import EventLocationPicker from '../components/EventLocationPicker.vue'
import type { Coordinate } from '../map/projection'
import { validCoordinate } from '../map/projection'
import { distanceMeters } from '../map/search-area'
import { formatTime, label } from '../services/labels'
import RiskMap from '../components/RiskMap.vue'
import ActivityHistory from '../components/ActivityHistory.vue'
import type { Marker } from '../map/adapter'
const canWrite = computed(() => !!session.value && session.value.user.role !== 'viewer')
let alive = true
onUnmounted(() => { alive = false })
const open = ref(false); const busy = ref(false); const error = ref(''); const search = ref(''); const status = ref(''); const page = ref(1); const selectedId = ref<number>()
const form = reactive({ task_code: '', device_id: 0, event_id: 0, road_scene: 'vehicle_breakdown', traffic_direction: '', target_distance_m: 150, target_longitude: null as number | null, target_latitude: null as number | null })
const occupied = computed(() => new Set(data.tasks.filter(t=>!['completed','rejected','aborted','failed'].includes(t.task_status)).map(t=>t.device_id)))
const devices = computed(() => data.devices.filter(d => d.device_type === 'triangle' && d.enabled && !occupied.value.has(d.id)))
const detailId = computed(()=>detailRoute(route.value)?.section==='/triangle-tasks'?detailRoute(route.value)?.id:undefined)
watch(detailId,id=>{selectedId.value=id},{immediate:true})
const reference = computed(()=>data.events.find(e=>e.id===form.event_id)?.location.coordinates)
const target = computed<Coordinate|undefined>({get:():Coordinate|undefined=>form.target_longitude!==null&&form.target_latitude!==null?[form.target_longitude,form.target_latitude]:undefined,set:(point:Coordinate|undefined)=>{form.target_longitude=point?.[0]??null;form.target_latitude=point?.[1]??null}})
const groundDistance = computed(()=>target.value&&reference.value?distanceMeters(target.value,reference.value):undefined)
function openCreate(eventId=0) { if(busy.value)return; Object.assign(form,{task_code:'',device_id:0,event_id:eventId,road_scene:'vehicle_breakdown',traffic_direction:'',target_distance_m:150,target_longitude:null,target_latitude:null});error.value='';open.value=true }
watch(routeQuery,query=>{const id=queryId(query,'event_id');if(canWrite.value&&query.get('create')==='1'&&id)openCreate(id)},{immediate:true})
const events = computed(() => data.events.filter(e => !['closed','invalid'].includes(e.event_status)))
const filtered = computed(() => data.tasks.filter(t => (!status.value || t.task_status === status.value) && t.task_code.toLowerCase().includes(search.value.toLowerCase())))
const rows = computed(() => filtered.value.slice((page.value - 1) * 20, page.value * 20))
const selected = computed(() => data.tasks.find(t => t.id === selectedId.value))
const markers = computed<Marker[]>(() => {
  const task = selected.value; if (!task) return []
  const list: Marker[] = [{ id: task.id, kind: 'task_target', label: '任务目标点', position: task.target_position.coordinates, status: taskLabels[task.task_status] || task.task_status }]
  if (task.actual_position) list.push({ id: task.id, kind: 'task_actual', label: '任务实际点', position: task.actual_position.coordinates, status: '设备确认位置' })
  const event = data.events.find(e => e.id === task.event_id)
  if (event) list.push({ id: event.id, kind: 'event', label: event.title, eventType: event.event_type, position: event.location.coordinates, status: label(event.event_status) })
  const device = data.devices.find(d => d.id === task.device_id); const current = data.statuses.get(task.device_id)?.current_position
  if (device && current) list.push({ id: device.id, kind: 'triangle', label: '设备当前位置', position: current.coordinates, status: label(data.statuses.get(device.id)?.work_status) })
  return list
})
function selectEvent() {
  const event = events.value.find(e => e.id === form.event_id)
  if (event) { form.target_longitude = null; form.target_latitude = null }
}
watch(() => filtered.value.length, length => { page.value = Math.min(page.value, Math.max(1, Math.ceil(length / 20))) })
async function create() {
  if (busy.value) return
  if (!target.value || !validCoordinate(target.value) || !devices.value.some(d=>d.id===form.device_id) || !events.value.some(e=>e.id===form.event_id)) {error.value='请选择可用设备、未结束事件，并在地图上标注任务目标点';return}
  busy.value = true; error.value = ''
  try { await api('/api/v1/triangle-tasks', { method: 'POST', body: JSON.stringify(form) }); open.value = false; await refresh(); ElMessage.success('任务已创建') }
  catch (e) { error.value = e instanceof Error ? e.message : '任务创建失败' }
  finally { busy.value = false }
}
const actionLabels: Record<string, string> = { start: '启动自检', 'request-return': '申请回收', abort: '取消未执行任务' }
async function action(id: number, name: string) {
  if (busy.value || !alive) return
  busy.value = true
  try { await ElMessageBox.confirm(`${actionLabels[name]}？运动与安全仍由设备本地执行。`, '确认任务操作', { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' }) } catch { busy.value = false; return }
  if (!alive) { busy.value = false; return }
  busy.value = true; error.value = ''
  try { await api(`/api/v1/triangle-tasks/${id}/${name}`, { method: 'POST' }); await refresh() }
  catch (e) { error.value = e instanceof Error ? e.message : '操作失败' }
  finally { busy.value = false }
}
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">布设与回收</p><h1>三角警示牌任务</h1><p class="muted">任务回收完成后，道路事件仍需单独处置。云端任务不替代本地急停与避障。</p></div><ElButton v-if="canWrite" type="primary" @click="openCreate()">创建任务</ElButton><ElButton v-if="detailId" @click="navigate('/triangle-tasks')">返回任务列表</ElButton></section>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" />
  <section v-if="!detailId" class="panel"><div class="map-toolbar"><input v-model="search" aria-label="搜索任务编号" placeholder="搜索任务编号" @input="page = 1"><select v-model="status" aria-label="筛选任务状态" @change="page = 1"><option value="">全部状态</option><option v-for="(text, key) in taskLabels" :key="key" :value="key">{{ text }}</option></select></div>
    <ElTable :data="rows" empty-text="暂无三角牌任务" @row-click="selectedId = $event.id"><ElTableColumn prop="task_code" label="任务编号" min-width="160" /><ElTableColumn label="设备" min-width="130"><template #default="{ row }">{{ data.devices.find(d => d.id === row.device_id)?.device_code || row.device_id }}</template></ElTableColumn><ElTableColumn label="道路事件" min-width="130"><template #default="{ row }">{{ data.events.find(e => e.id === row.event_id)?.event_code || row.event_id }}</template></ElTableColumn><ElTableColumn label="任务状态" width="120"><template #default="{ row }">{{ taskLabels[row.task_status] }}</template></ElTableColumn><ElTableColumn label="创建时间" min-width="170"><template #default="{ row }">{{ formatTime(row.created_at) }}</template></ElTableColumn><ElTableColumn label="操作" min-width="200"><template #default="{ row }"><ElButton link @click.stop="selectedId = row.id">详情</ElButton><ElButton v-for="name in canWrite ? taskActions(row.task_status) : []" :key="name" link :disabled="busy" @click.stop="action(row.id, name)">{{ actionLabels[name] }}</ElButton></template></ElTableColumn></ElTable>
    <ElPagination v-model:current-page="page" :page-size="20" :total="filtered.length" layout="total, prev, pager, next" /></section>
  <section v-if="detailId && !selected" class="panel"><p>{{ data.loading ? '正在读取任务…' : data.error ? '任务数据读取失败，请刷新重试' : '任务不存在或当前账号无法查看' }}</p></section>
  <section v-if="selected" class="panel map-panel"><h2>{{ selected.task_code }} · {{ taskLabels[selected.task_status] }}</h2><div class="workflow-actions"><ElButton v-for="name in canWrite ? taskActions(selected.task_status) : []" :key="name" :disabled="busy" @click="action(selected.id,name)">{{ actionLabels[name] }}</ElButton><ElButton @click="navigate(`/events/${selected.event_id}`)">关联事件</ElButton></div><p class="task-legend"><span><UiIcon name="target" :size="19" />目标点</span><span><UiIcon name="actual" :size="19" />任务实际点</span><span><UiIcon name="devices" :size="19" />设备当前位置</span><span><UiIcon name="events" :size="19" />道路事件</span></p><p class="muted">同坐标标记分开展示，以引线连接真实坐标；不会修改设备位置。</p><RiskMap :key="selected.id" :markers="markers" /><dl class="detail-list"><dt>任务 ID / 版本</dt><dd>{{ selected.id }} / {{ selected.revision }}</dd><dt>道路场景</dt><dd>{{ label(selected.road_scene) }}</dd><dt>交通方向</dt><dd>{{ selected.traffic_direction }}</dd><dt>计划布设距离</dt><dd>{{ selected.target_distance_m }} 米</dd><dt>事件至目标地理距离</dt><dd>{{ selected.event_target_distance_m.toFixed(2) }} 米（直线测地距离）</dd><dt>实际点偏差</dt><dd>{{ selected.position_error_m == null ? '尚未确认' : `${selected.position_error_m.toFixed(2)} 米` }}</dd><dt>启动</dt><dd>{{ formatTime(selected.started_at) }}</dd><dt>到位</dt><dd>{{ formatTime(selected.deployed_at) }}</dd><dt>申请回收</dt><dd>{{ formatTime(selected.return_requested_at) }}</dd><dt>回收完成</dt><dd>{{ formatTime(selected.returned_at) }}</dd><dt>任务结束</dt><dd>{{ formatTime(selected.completed_at) }}</dd><dt>异常说明</dt><dd>{{ selected.failure_reason || '暂无记录' }}</dd></dl></section>
  <section v-if="selected" class="panel"><ActivityHistory :key="selected.id" scope="triangle" :id="selected.id" :version="selected.revision" /></section>
  <ElDialog v-model="open" class="triangle-task-dialog" title="创建三角牌任务" width="min(96vw, 1050px)" destroy-on-close :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy"><form class="task-form triangle-create-form" @submit.prevent="create"><label>任务编号<input v-model="form.task_code" required maxlength="64" pattern="[A-Za-z0-9][A-Za-z0-9_.-]*"></label><label>三角警示牌<select v-model.number="form.device_id" required><option :value="0" disabled>请选择</option><option v-for="d in devices" :key="d.id" :value="d.id">{{ d.device_code }} · {{ d.name }}</option></select></label><label>关联事件<select v-model.number="form.event_id" required @change="selectEvent"><option :value="0" disabled>请选择</option><option v-for="e in events" :key="e.id" :value="e.id">{{ e.event_code }} · {{ e.title }}</option></select></label><label>道路场景<select v-model="form.road_scene"><option v-for="kind in ['vehicle_breakdown','traffic_accident','road_maintenance','temporary_construction','other']" :key="kind" :value="kind">{{ label(kind) }}</option></select></label><label>交通方向<input v-model="form.traffic_direction" required maxlength="128" placeholder="如：北向南，来车方向"></label><label>计划距离（米）<input v-model.number="form.target_distance_m" type="number" min="0.1" max="10000" step="any" required></label><EventLocationPicker v-model="target" purpose="task" :reference="reference" /><p v-if="groundDistance !== undefined" class="muted">事件至目标的直线距离约 {{ groundDistance.toFixed(1) }} 米；计划距离仍按现场方案填写。</p><p v-if="!devices.length" class="muted">暂无可用三角牌：请先登记设备，或等待已有任务结束释放设备。</p><ElButton type="primary" native-type="submit" :loading="busy" :disabled="!target || !form.device_id || !form.event_id">创建</ElButton></form></ElDialog>
</template>
