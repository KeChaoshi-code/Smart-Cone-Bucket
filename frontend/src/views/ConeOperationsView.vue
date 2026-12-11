<script setup lang="ts">
import { computed, onUnmounted, reactive, ref, watch } from 'vue'
import { ElAlert, ElButton, ElDialog, ElMessage, ElMessageBox, ElPagination, ElTable, ElTableColumn, ElTimeline, ElTimelineItem } from 'element-plus'
import RiskMap from '../components/RiskMap.vue'
import UiIcon from '../components/UiIcon.vue'
import RelatedAlarms from '../components/RelatedAlarms.vue'
import { route, routeQuery, navigate } from '../router'
import { queryId } from '../services/navigation'
import { detailRoute } from '../services/detail-route'
import DeviceTrack from '../components/DeviceTrack.vue'
import { api } from '../services/api'
import { data, refresh } from '../services/data'
import { session } from '../services/auth'
import { coneActions, coneActionLabels, coneHistoryLabels, coneStates, layoutLabels } from '../services/cones'
import { formatTime, label } from '../services/labels'
import type { ConeHistory, ConeMember, ConeOperation, PositionSample } from '../types'
import type { Marker } from '../map/adapter'
import type { MapGeometry } from '../map/geometry'

const detailId=computed(()=>detailRoute(route.value)?.section==='/cone-operations' ? detailRoute(route.value)?.id : undefined)
const canWrite = computed(() => session.value?.user.role === 'admin' || session.value?.user.role === 'operator')
const search = ref(''); const state = ref(''); const page = ref(1); const selectedId = ref<number>()
watch(detailId,id=>{selectedId.value=id},{immediate:true})
const trackDeviceId = ref<number>()
const linkLabels: Record<string, string> = { manual_app: '人工主控', idle: '未主控', connected: '已连接', lost: '链路丢失', unknown: '未知' }
const selected = computed(() => data.operations.find(operation => operation.id === selectedId.value))
const filtered = computed(() => data.operations.filter(operation => (!state.value || operation.operation_status === state.value) && `${operation.operation_code} ${operation.name}`.toLowerCase().includes(search.value.toLowerCase())))
const rows = computed(() => filtered.value.slice((page.value - 1) * 10, page.value * 10))
const busy = ref(false); const error = ref(''); const open = ref(false); const editingId = ref<number>()
const defaults = () => ({ operation_code: '', name: '', event_id: 0, master_device_id: 0, default_follow_spacing_m: 1.5, speed_limit_mps: 0.5, layout_label: '' })
const form = reactive(defaults())
const editing = computed(() => data.operations.find(operation => operation.id === editingId.value))
const editableGroup = computed(() => !!selected.value && ['created','grouping'].includes(selected.value.operation_status))
const occupied = computed(() => new Set(data.operations.filter(operation => !['completed','failed','aborted'].includes(operation.operation_status) && operation.id !== selectedId.value).flatMap(operation => operation.members.map(member => member.device_id))))
const masters = computed(() => {
  const reserved = new Set(data.operations.filter(operation => !['completed','failed','aborted'].includes(operation.operation_status) && operation.id !== editingId.value).flatMap(operation => operation.members.map(member => member.device_id)))
  return data.devices.filter(device => device.enabled && device.device_type === 'master_cone' && !reserved.has(device.id))
})
const available = computed(() => data.devices.filter(device => device.enabled && device.device_type === (assignment.role === 'master' ? 'master_cone' : 'slave_cone') && !occupied.value.has(device.id)))
const events = computed(() => data.events.filter(event => !['closed','invalid'].includes(event.event_status)))
const assignmentOpen = ref(false)
const assignment = reactive({ device_id: 0, role: 'slave' as 'master' | 'slave', sequence_no: 1, follow_spacing_m: null as number | null })
const historyPage=ref(0)
const track = ref<PositionSample[]>([]); const history = ref<ConeHistory[]>([]); const detailError = ref(''); const detailLoading = ref(false)
let request: AbortController | undefined; let timer: ReturnType<typeof setTimeout> | undefined; let alive = true

function deviceName(id: number) { return data.devices.find(device => device.id === id)?.device_code || String(id) }
function edit(operation?: ConeOperation) {
  editingId.value = operation?.id
  Object.assign(form, defaults(), operation ? { operation_code: operation.operation_code, name: operation.name, event_id: operation.event_id,
    master_device_id: operation.master_device_id, default_follow_spacing_m: operation.default_follow_spacing_m,
    speed_limit_mps: operation.speed_limit_mps, layout_label: operation.layout_label || '' } : {})
  error.value = ''; open.value = true
}
watch(routeQuery,query=>{const id=queryId(query,'event_id');if(canWrite.value&&query.get('create')==='1'&&id){edit();form.event_id=id}},{immediate:true})
async function save() {
  if (busy.value) return
  busy.value = true; error.value = ''
  try {
    let body: Record<string, unknown>
    if (editing.value) {
      body = { expected_revision: editing.value.revision, name: form.name, layout_label: form.layout_label || null }
      if (['created','grouping'].includes(editing.value.operation_status)) Object.assign(body, { default_follow_spacing_m: form.default_follow_spacing_m, speed_limit_mps: form.speed_limit_mps })
    } else body = { ...form, layout_label: form.layout_label || null }
    const result = await api<ConeOperation>(editing.value ? `/api/v1/cone-operations/${editing.value.id}` : '/api/v1/cone-operations', { method: editing.value ? 'PATCH' : 'POST', body: JSON.stringify(body) })
    if (alive) { selectedId.value = result.id; navigate(`/cone-operations/${result.id}`); open.value = false; ElMessage.success('作业资料已保存'); await refresh() }
  } catch (exception) { if (alive) error.value = exception instanceof Error ? exception.message : '保存失败' }
  finally { busy.value = false }
}
function group(member?: ConeMember) {
  Object.assign(assignment, { device_id: member?.device_id || 0, role: member?.role || 'slave', sequence_no: member?.sequence_no ?? (selected.value?.members.filter(item => item.role === 'slave').length || 0) + 1, follow_spacing_m: member?.follow_spacing_m ?? null })
  error.value = ''; assignmentOpen.value = true
}
function groupById(id: number) { group(selected.value?.members.find(member => member.device_id === id)) }
function removeById(id: number) { const member = selected.value?.members.find(item => item.device_id === id); if (member) void remove(member) }
async function saveGroup() {
  if (busy.value || !selected.value) return
  busy.value = true; error.value = ''
  try {
    await api(`/api/v1/cone-operations/${selected.value.id}/devices`, { method: 'POST', body: JSON.stringify({ ...assignment, sequence_no: assignment.role === 'master' ? 0 : assignment.sequence_no,
      follow_spacing_m: assignment.role === 'master' || assignment.follow_spacing_m === null || String(assignment.follow_spacing_m) === '' ? null : assignment.follow_spacing_m, expected_revision: selected.value.revision }) })
    if (alive) { assignmentOpen.value = false; await refresh(); ElMessage.success('编组已更新，设备需重新同步配置') }
  } catch (exception) { if (alive) error.value = exception instanceof Error ? exception.message : '编组失败' }
  finally { busy.value = false }
}
async function remove(member: ConeMember) {
  if (!selected.value || busy.value || !alive) return
  const operation = selected.value
  busy.value = true
  try { await ElMessageBox.confirm('从作业编组中移除此设备？此操作不控制底盘。', '移除成员', { confirmButtonText: '移除', cancelButtonText: '取消' }) } catch { busy.value = false; return }
  if (!alive) { busy.value = false; return }
  try { await api(`/api/v1/cone-operations/${operation.id}/devices/${member.device_id}`, { method: 'DELETE', body: JSON.stringify({ expected_revision: operation.revision, local_result_confirmed: true }) }); await refresh() }
  catch (exception) { error.value = exception instanceof Error ? exception.message : '移除失败' }
  finally { busy.value = false }
}
async function action(operation: ConeOperation, name: string) {
  if (busy.value || !alive) return
  busy.value = true
  let reason: string | undefined
  try {
    if (['pause','fail'].includes(name)) reason = (await ElMessageBox.prompt('填写现场已确认的原因；此处只登记状态，不发送运动指令。', coneActionLabels[name], { inputValidator: value => !!value?.trim() || '请填写原因', confirmButtonText: '登记', cancelButtonText: '取消' })).value.trim()
    else await ElMessageBox.confirm('确认现场已执行或已确认相应准备工作？平台只记录作业状态，不控制设备运动。', coneActionLabels[name], { confirmButtonText: '确认并记录', cancelButtonText: '取消' })
  } catch { busy.value = false; return }
  if (!alive) { busy.value = false; return }
  busy.value = true; error.value = ''
  try { await api(`/api/v1/cone-operations/${operation.id}/${name}`, { method: 'POST', body: JSON.stringify({ expected_revision: operation.revision, local_result_confirmed: true, reason }) }); await refresh() }
  catch (exception) { error.value = exception instanceof Error ? exception.message : '操作失败'; await refresh() }
  finally { busy.value = false }
}
async function loadDetails() {
  if (!selectedId.value) return
  request?.abort(); const controller = new AbortController(); request = controller
  detailLoading.value = true; detailError.value = ''
  const id = selectedId.value
  try {
    const [positions, entries] = await Promise.all([api<PositionSample[]>(`/api/v1/cone-operations/${id}/master-track?limit=1000`, { signal: controller.signal }), api<ConeHistory[]>(`/api/v1/cone-operations/${id}/history?limit=50&offset=${historyPage.value*50}`, { signal: controller.signal })])
    if (alive && !controller.signal.aborted && selectedId.value === id) { track.value = positions; history.value = entries }
  } catch (exception) { if (alive && !controller.signal.aborted) detailError.value = exception instanceof Error ? exception.message : '详情读取失败' }
  finally { if (request === controller) detailLoading.value = false }
}
watch(() => filtered.value.length, length => { page.value = Math.min(page.value, Math.max(1, Math.ceil(length / 10))) })
watch(historyPage,()=>{history.value=[];void loadDetails()})
watch(selectedId, () => { historyPage.value=0; track.value = []; history.value = []; request?.abort() })
watch(selectedId, () => { trackDeviceId.value = undefined })
watch(() => [selectedId.value, selected.value?.revision, selected.value ? data.statuses.get(selected.value.master_device_id)?.position_recorded_at : null], () => {
  clearTimeout(timer); timer = setTimeout(() => { void loadDetails() }, 200)
}, { immediate: true })
onUnmounted(() => { alive = false; clearTimeout(timer); request?.abort() })
const markers = computed<Marker[]>(() => {
  const operation = selected.value; if (!operation) return []
  const result: Marker[] = []
  const event = data.events.find(item => item.id === operation.event_id)
  if (event) result.push({ id: event.id, kind: 'event', label: event.title, eventType: event.event_type, position: event.location.coordinates, status: label(event.event_status) })
  for (const member of operation.members) {
    const current = data.statuses.get(member.device_id)?.current_position
    if (current) result.push({ id: member.device_id, kind: member.role === 'master' ? 'master_cone' : 'slave_cone', label: `${deviceName(member.device_id)} · 当前`, position: current.coordinates, status: coneStates[member.device_operation_status] || member.device_operation_status })
    if (member.parked_position) result.push({ id: member.id, kind: 'cone_parked', label: `${deviceName(member.device_id)} · 驻车确认点`, position: member.parked_position.coordinates, status: formatTime(member.parked_at) })
  }
  return result
})
const geometries = computed<MapGeometry[]>(() => {
  const result: MapGeometry[] = []; const operation = selected.value
  if (!operation) return result
  if (operation.actual_geometry) result.push({ id: `cone-${operation.id}-actual`, label: '实际作业区域', kind: 'actual', geometry: operation.actual_geometry })
  if (track.value.length >= 2) result.push({ id: `cone-${operation.id}-track`, label: '主锥桶实际轨迹', kind: 'track', geometry: { type: 'LineString', coordinates: track.value.map(sample => sample.position.coordinates) } })
  return result
})
function historyDescription(entry: ConeHistory) {
  if (typeof entry.details.reason === 'string') return entry.details.reason
  if (Array.isArray(entry.details.parked_coordinates)) return `实际驻车坐标：${entry.details.parked_coordinates.join(', ')}`
  if (typeof entry.details.sequence_no === 'number') return `队列顺序：${entry.details.sequence_no}`
  return entry.device_id ? deviceName(entry.device_id) : ''
}
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">人工主控 · 协同跟随</p><h1>协同锥桶作业</h1><p class="muted">现场 App 控制主锥桶，设备本地协同跟随；平台记录驻车、入队和作业进展。</p></div><ElButton v-if="canWrite && !detailId" type="primary" @click="edit()"><UiIcon name="cones" :size="19" />创建作业</ElButton></section>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" />
  <section v-if="!detailId" class="panel"><div class="map-toolbar"><input v-model="search" placeholder="搜索作业编号或名称" aria-label="搜索锥桶作业" @input="page = 1"><select v-model="state" aria-label="筛选作业状态" @change="page = 1"><option value="">全部状态</option><option v-for="kind in ['created','grouping','ready','active','returning','completed','paused','failed','aborted']" :key="kind" :value="kind">{{ coneStates[kind] }}</option></select><span class="muted">共 {{ filtered.length }} 项</span></div>
    <ElTable :data="rows" empty-text="暂无锥桶作业" @row-click="navigate(`/cone-operations/${$event.id}`)"><ElTableColumn prop="operation_code" label="作业编号" min-width="170" /><ElTableColumn prop="name" label="名称" min-width="150" /><ElTableColumn label="事件" min-width="150"><template #default="{row}">{{ data.events.find(event => event.id === row.event_id)?.event_code || row.event_id }}</template></ElTableColumn><ElTableColumn label="主锥桶" min-width="160"><template #default="{row}">{{ deviceName(row.master_device_id) }}</template></ElTableColumn><ElTableColumn label="从锥桶" width="75"><template #default="{row}">{{ row.members.filter((member: ConeMember) => member.role === 'slave').length }}</template></ElTableColumn><ElTableColumn label="状态" width="105"><template #default="{row}">{{ coneStates[row.operation_status] }}</template></ElTableColumn><ElTableColumn label="开始 / 完成" min-width="175"><template #default="{row}">{{ formatTime(row.started_at) }}<br>{{ formatTime(row.completed_at) }}</template></ElTableColumn><ElTableColumn label="查看" width="80"><template #default="{row}"><ElButton link @click.stop="navigate(`/cone-operations/${row.id}`)">详情</ElButton></template></ElTableColumn></ElTable>
    <ElPagination v-model:current-page="page" :total="filtered.length" :page-size="10" layout="total, prev, pager, next" />
  </section>
  <section v-if="detailId" class="panel"><ElButton @click="navigate('/cone-operations')">返回作业列表</ElButton><p v-if="!selected" role="status">{{ data.loading || !data.updatedAt ? '正在读取作业…' : data.error ? '作业资料读取失败，请刷新重试。' : '作业不存在或当前账号无法查看。' }}</p><ElButton v-if="!selected" :loading="data.loading" @click="refresh">重新读取</ElButton></section>
  <ElAlert v-if="!canWrite" title="只读访问：当前账号可查看作业、轨迹与告警，不能修改作业资料。" type="info" :closable="false" />
  <template v-if="selected">
    <section class="panel map-panel"><div class="cone-settings"><h2>{{ selected.name }}</h2><span>{{ coneStates[selected.operation_status] }}</span><ElButton v-if="canWrite && !['completed','failed','aborted'].includes(selected.operation_status)" @click="edit(selected)">编辑资料</ElButton><ElButton v-if="canWrite && editableGroup" @click="group()">调整设备编组</ElButton><ElButton v-for="name in canWrite ? coneActions[selected.operation_status] || [] : []" :key="name" :disabled="busy || (name === 'complete' && selected.members.some(member => member.device_operation_status !== 'returned'))" @click="action(selected, name)">{{ coneActionLabels[name] }}</ElButton></div>
      <p class="cone-summary muted">作业编号 {{ selected.operation_code }} · 默认间距 {{ selected.default_follow_spacing_m }} 米 · 登记低速限值 {{ selected.speed_limit_mps }} 米/秒 · 实际作业形态：{{ selected.layout_label ? layoutLabels[selected.layout_label] : '未标注' }}。形态标签只描述结果，不生成目标阵列或运动指令。</p>
      <p class="cone-summary"><a :href="`/events/${selected.event_id}`" @click.prevent="navigate(`/events/${selected.event_id}`)">关联道路事件：{{ data.events.find(e=>e.id===selected?.event_id)?.title || selected.event_id }} →</a></p><p v-if="detailLoading" class="cone-summary muted" role="status">正在读取轨迹和历史…</p><ElButton v-if="detailError" @click="loadDetails">重试详情</ElButton><ElAlert v-if="selected.failure_reason" :title="selected.failure_reason" type="warning" :closable="false" />
      <ElAlert v-if="detailError" :title="detailError" type="error" :closable="false" />
      <RiskMap :key="selected.id" :markers="markers" :geometries="geometries" />
      <div class="map-legend"><span><i class="geometry-key track"></i>主锥桶实际轨迹</span><span><i class="geometry-key"></i>实际作业区域</span><span><UiIcon name="location" :size="19" />设备当前点</span><span><UiIcon name="parked" :size="19" />独立驻车确认点</span><span class="muted">轨迹最多显示最近 1000 个实测点</span></div>
      <p class="cone-summary muted">{{ selected.actual_geometry ? (['returning','completed','failed','aborted'].includes(selected.operation_status) ? '区域保留回收前的布设记录；当前点随设备更新，驻车点保留确认历史。' : '区域来自实际驻车点；只有明确围护标注且主锥桶实际轨迹满足闭合条件时才形成多边形。') : '暂无可形成有效区域的实测驻车点；不会用理想点位补齐区域。' }}</p>
      <ElTable :data="[...selected.members]" empty-text="暂无编组成员"><ElTableColumn label="设备" min-width="170"><template #default="{row}"><a :href="`/devices/${row.device_id}`" @click.prevent="navigate(`/devices/${row.device_id}`)">{{ deviceName(row.device_id) }} →</a></template></ElTableColumn><ElTableColumn label="角色 / 顺序" width="110"><template #default="{row}">{{ row.role === 'master' ? '主锥桶' : '从锥桶' }} / {{ row.sequence_no }}</template></ElTableColumn><ElTableColumn label="跟随间距" width="120"><template #default="{row}">{{ row.effective_follow_spacing_m == null ? '主锥桶无前车' : `${row.effective_follow_spacing_m} 米` }}</template></ElTableColumn><ElTableColumn label="现场状态" min-width="120"><template #default="{row}">{{ coneStates[row.device_operation_status] }}</template></ElTableColumn><ElTableColumn label="当前实际位置" min-width="215"><template #default="{row}">{{ data.statuses.get(row.device_id)?.current_position?.coordinates.join(', ') || '尚未上报' }}</template></ElTableColumn><ElTableColumn label="驻车确认位置" min-width="215"><template #default="{row}">{{ row.parked_position?.coordinates.join(', ') || '尚未确认' }}<br><small class="muted">{{ formatTime(row.parked_at) }}</small></template></ElTableColumn><ElTableColumn label="重新编队 / 回收" min-width="170"><template #default="{row}">{{ formatTime(row.rejoined_at) }}<br>{{ formatTime(row.returned_at) }}</template></ElTableColumn><ElTableColumn label="异常" min-width="140"><template #default="{row}">{{ row.failure_reason || '无已报告异常' }}</template></ElTableColumn><ElTableColumn v-if="canWrite && editableGroup" label="编组管理" min-width="150"><template #default="{row}"><ElButton link @click="groupById(row.device_id)">设置</ElButton><ElButton v-if="row.role === 'slave'" link :disabled="busy" @click="removeById(row.device_id)">移除</ElButton></template></ElTableColumn></ElTable>
    </section>
    <section class="panel"><RelatedAlarms :operation-id="selected.id" /></section><section class="panel"><h2>现场控制与协同测量</h2><ElAlert v-if="selected.members.some(m=>m.control_link_status==='lost')" title="主控链路异常：请在现场 App 检查控制连接。" type="error" :closable="false" /><ElAlert v-if="selected.members.some(m=>m.follow_link_status==='lost' || m.device_operation_status==='follow_lost')" title="协同跟随异常：请现场检查设备状态，平台不发送恢复运动指令。" type="warning" :closable="false" /><ElTable :data="[...selected.members]" empty-text="暂无成员测量"><ElTableColumn label="设备" min-width="165"><template #default="{ row }"><a :href="`/devices/${row.device_id}`" @click.prevent="navigate(`/devices/${row.device_id}`)">{{ deviceName(row.device_id) }} →</a></template></ElTableColumn><ElTableColumn label="控制 / 跟随链路" min-width="165"><template #default="{ row }">{{ linkLabels[row.role === 'master' ? row.control_link_status : row.follow_link_status] || '未测得' }}<small v-if="row.role === 'master'" class="block muted">{{ linkLabels[row.control_mode] || '主控模式未知' }}</small></template></ElTableColumn><ElTableColumn label="实际 / 登记间距" min-width="170"><template #default="{ row }">{{ row.actual_follow_spacing_m == null ? '未测得' : `${row.actual_follow_spacing_m} 米` }} / {{ row.effective_follow_spacing_m == null ? '不适用' : `${row.effective_follow_spacing_m} 米` }}</template></ElTableColumn><ElTableColumn label="采样时间" min-width="170"><template #default="{ row }">{{ formatTime(row.report_recorded_at) }}</template></ElTableColumn></ElTable>
      <label>主从锥桶历史轨迹<select v-model.number="trackDeviceId" aria-label="选择作业轨迹设备"><option :value="undefined">请选择成员</option><option v-for="member in selected.members" :key="member.device_id" :value="member.device_id">{{ member.role === 'master' ? '主锥桶' : `从锥桶 ${member.sequence_no}` }} · {{ deviceName(member.device_id) }}</option></select></label><DeviceTrack v-if="trackDeviceId" :key="`${selected.id}-${trackDeviceId}`" :device-id="trackDeviceId" :start-time="selected.started_at || selected.created_at" :end-time="selected.completed_at" />
    </section>
    <section class="panel"><header class="panel-heading"><h2>作业与现场确认记录</h2><ElButton :loading="detailLoading" @click="loadDetails">刷新记录</ElButton></header><ElTimeline><ElTimelineItem v-for="entry in history" :key="entry.id" :timestamp="formatTime(entry.created_at)"><strong>{{ coneHistoryLabels[entry.action] || entry.action }}</strong><p v-if="entry.new_status">{{ entry.old_status ? `从${coneStates[entry.old_status] || entry.old_status}变为` : '' }}{{ coneStates[entry.new_status] || entry.new_status }}</p><p class="muted">{{ historyDescription(entry) }}</p><small class="muted">{{ entry.actor_type === 'device' ? '设备同步' : '管理端 / 现场 App 同步' }}</small></ElTimelineItem></ElTimeline><p v-if="!history.length" class="muted">{{ detailLoading ? '正在读取记录…' : '暂无历史记录' }}</p><div class="map-toolbar"><ElButton :disabled="detailLoading || historyPage===0" @click="historyPage--">上一页</ElButton><span>第 {{ historyPage+1 }} 页 · 每页 50 条</span><ElButton :disabled="detailLoading || history.length<50" @click="historyPage++">下一页</ElButton></div></section>
  </template>
  <ElDialog v-model="open" :title="editing ? '编辑作业资料' : '创建锥桶作业'" width="min(94vw, 580px)" :close-on-click-modal="!busy"><ElAlert v-if="error" :title="error" type="error" :closable="false" /><form class="task-form" @submit.prevent="save"><label v-if="!editing">作业编号<input v-model="form.operation_code" required maxlength="64" pattern="[A-Za-z0-9][A-Za-z0-9_.-]*"></label><label>作业名称<input v-model="form.name" required maxlength="128"></label><template v-if="!editing"><label>关联道路事件<select v-model.number="form.event_id" required><option :value="0" disabled>请选择事件</option><option v-for="event in events" :key="event.id" :value="event.id">{{ event.event_code }} · {{ event.title }}</option></select></label><label>指定主锥桶<select v-model.number="form.master_device_id" required><option :value="0" disabled>请选择主锥桶</option><option v-for="device in masters" :key="device.id" :value="device.id">{{ device.device_code }} · {{ device.name }}</option></select></label></template><label>默认跟随间距（米）<input v-model.number="form.default_follow_spacing_m" type="number" min="0.3" max="20" step="0.1" required :disabled="!!editing && !['created','grouping'].includes(editing.operation_status)"></label><label>登记低速限值（米/秒）<input v-model.number="form.speed_limit_mps" type="number" min="0.05" max="1" step="0.05" required :disabled="!!editing && !['created','grouping'].includes(editing.operation_status)"></label><label>实际作业形态<select v-model="form.layout_label"><option value="">未标注</option><option v-for="(text,kind) in layoutLabels" :key="kind" :value="kind">{{ text }}</option></select></label><p class="muted">间距和限值是编组资料；实时速度、跟随控制和安全执行均在现场 App / 设备本地完成。</p><ElButton type="primary" native-type="submit" :loading="busy">保存资料</ElButton></form></ElDialog>
  <ElDialog v-model="assignmentOpen" title="调整设备编组" width="min(94vw, 540px)" :close-on-click-modal="!busy"><ElAlert v-if="error" :title="error" type="error" :closable="false" /><form class="task-form" @submit.prevent="saveGroup"><label>成员角色<select v-model="assignment.role"><option value="slave">从锥桶</option><option value="master">替换主锥桶</option></select></label><label>设备<select v-model.number="assignment.device_id" required><option :value="0" disabled>请选择设备</option><option v-for="device in available" :key="device.id" :value="device.id">{{ device.device_code }} · {{ device.name }}</option></select></label><template v-if="assignment.role === 'slave'"><label>跟随顺序<input v-model.number="assignment.sequence_no" type="number" min="1" max="63" step="1" required></label><label>单设备间距覆盖（留空沿用默认值）<input v-model.number="assignment.follow_spacing_m" type="number" min="0.3" max="20" step="0.1"></label></template><p class="muted">编组资料变化后，成员需在现场重新同步已确认的配置。平台不会据此遥控设备。</p><ElButton type="primary" native-type="submit" :loading="busy">保存编组</ElButton></form></ElDialog>
</template>
