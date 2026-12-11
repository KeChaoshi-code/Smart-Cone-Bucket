<script setup lang="ts">
import EventMapLegend from '../components/EventMapLegend.vue'
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { ElButton, ElDialog, ElInput, ElMessage, ElMessageBox, ElOption, ElPagination, ElSelect, ElTable, ElTableColumn, ElTag } from 'element-plus'
import EventEditor from '../components/EventEditor.vue'
import RiskMap from '../components/RiskMap.vue'
import MapSearch from '../components/MapSearch.vue'
import MapWorkspace from '../components/MapWorkspace.vue'
import { matchesEvent, withinArea } from '../map/search-area'
import type { SearchArea } from '../map/search-area'
import type { Marker } from '../map/adapter'
import type { RoadEvent } from '../types'
import { data, refresh } from '../services/data'
import { api } from '../services/api'
import { navigate, routeQuery } from '../router'
import { session } from '../services/auth'
import { label, formatTime } from '../services/labels'
const editorOpen = ref(false); const editing = ref<RoadEvent>()
const editorBusy = ref(false), mapSection = ref<HTMLElement>()
let alive = true
onUnmounted(() => { alive = false })
function editById(id: number) { const event = data.events.find(item => item.id === id); if (event) edit(event) }
function edit(event?: RoadEvent) { editing.value = event; editorOpen.value = true }
watch(routeQuery,query=>{if(query.get('create')==='1'&&session.value&&session.value.user.role!=='viewer')edit()},{immediate:true})
const search = ref(''); const status = ref(''); const page = ref(1); const changing = ref(false)
const area = ref<SearchArea>(), focus = ref<Marker>()
function changeArea(value?: SearchArea) { area.value = value; focus.value = undefined; page.value = 1 }
function locate(marker: Marker) {
  status.value = ''; search.value = ''; area.value = undefined; focus.value = {...marker}; page.value = 1
  void nextTick(() => mapSection.value?.scrollIntoView({behavior:'smooth',block:'start'}))
}
function locateEvent(id: number) {
  const event = data.events.find(item => item.id === id)
  if (event) locate({id:event.id,kind:'event',label:event.title,eventType:event.event_type,position:event.location.coordinates,status:label(event.event_status),zoom:17})
}
const focusedEvent = computed(() => focus.value?.kind === 'event' ? data.events.find(event => event.id === focus.value?.id) : undefined)
const filtered = computed(() => data.events.filter(e => (!status.value || e.event_status === status.value) && matchesEvent(e, search.value) && withinArea(e.location.coordinates, area.value)))
const markers = computed<Marker[]>(() => filtered.value.map(e => ({id:e.id,kind:'event',label:e.title,eventType:e.event_type,position:e.location.coordinates,status:label(e.event_status)})))
const rows = computed(() => filtered.value.slice((page.value - 1) * 10, page.value * 10))
watch(() => filtered.value.length, length => { page.value = Math.min(page.value, Math.max(1, Math.ceil(length / 10))) })
async function transition(id: number, title: string, action: string) {
  if (changing.value || !alive) return
  changing.value = true
  try { await ElMessageBox.confirm(`确认对「${title}」执行${label(action)}？`, '事件状态变更', { confirmButtonText: '确认', cancelButtonText: '取消', type: 'warning' }) } catch { changing.value = false; return }
  if (!alive) { changing.value = false; return }
  try { await api(`/api/v1/events/${id}/${action}`, { method: 'POST', body: JSON.stringify({ description: 'Web 管理端操作' }) }); ElMessage.success('事件状态已更新'); await refresh() }
  catch (e) { ElMessage.error(e instanceof Error ? e.message : '操作失败') }
  finally { changing.value = false }
}
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">风险事件处置</p><h1>道路风险事件</h1><p class="muted">从待处理到关闭，保留每一步处置记录。</p></div><ElButton v-if="session?.user.role !== 'viewer'" type="primary" @click="edit()">创建事件</ElButton><span class="status-caption">{{ session?.user.role === 'viewer' ? '只读访问' : '可执行事件状态操作' }}</span></section>
  <section ref="mapSection" class="panel event-map-panel"><MapWorkspace title="道路事件地图" subtitle="搜索道路、浏览事件位置，可放大查看" return-label="返回事件列表"><template #actions><ElButton v-if="session?.user.role !== 'viewer'" native-type="button" type="primary" @click="edit()">{{ area ? '在当前区域创建事件' : '创建事件' }}</ElButton></template><MapSearch :events="data.events" :area="area" @area="changeArea" @focus="locate" @reset="changeArea()" /><RiskMap :markers="markers" :focus="focus" :area="area" @select="focus={...$event}" /><div class="map-legend" aria-label="事件类型图例"><EventMapLegend /></div><div class="map-summary"><span>{{ area ? `${area.name}范围内` : '当前筛选条件下' }}共 {{ filtered.length }} 起事件；点击标记查看位置。</span><template v-if="focusedEvent"><strong>{{ focusedEvent.title }}</strong><ElButton native-type="button" link type="primary" @click="navigate(`/events/${focusedEvent!.id}`)">查看事件详情</ElButton></template></div></MapWorkspace></section>
  <section class="panel"><div class="table-tools"><ElInput v-model="search" placeholder="搜索事件编号、类型、道路或说明" clearable @input="page = 1" aria-label="搜索事件" /><ElSelect v-model="status" placeholder="全部事件状态" clearable @change="page = 1" aria-label="筛选事件状态"><ElOption v-for="item in ['pending','active','closing','closed','invalid']" :key="item" :value="item" :label="label(item)" /></ElSelect><span class="muted">共 {{ filtered.length }} 起</span></div>
  <ElTable :data="rows" empty-text="暂无匹配事件"><ElTableColumn prop="event_code" label="事件编号" min-width="230" show-overflow-tooltip /><ElTableColumn prop="road_name" label="道路名称" min-width="170" show-overflow-tooltip /><ElTableColumn prop="description" label="事件说明" min-width="200" show-overflow-tooltip /><ElTableColumn label="类型" min-width="110"><template #default="{row}">{{ label(row.event_type) }}</template></ElTableColumn><ElTableColumn label="状态" min-width="100"><template #default="{row}"><ElTag :type="row.event_status === 'active' ? 'warning' : 'info'">{{ label(row.event_status) }}</ElTag></template></ElTableColumn><ElTableColumn label="风险等级" min-width="100"><template #default="{row}">{{ label(row.severity) }}</template></ElTableColumn><ElTableColumn label="创建时间" min-width="170"><template #default="{row}">{{ formatTime(row.created_at) }}</template></ElTableColumn><ElTableColumn label="操作" min-width="215" fixed="right"><template #default="{row}"><ElButton link type="primary" @click="locateEvent(row.id)">定位</ElButton><ElButton link type="primary" @click="navigate(`/events/${row.id}`)">详情</ElButton><template v-if="session?.user.role !== 'viewer'"><ElButton v-if="!['closed','invalid'].includes(row.event_status)" link :disabled="changing" @click="editById(row.id)">编辑</ElButton><ElButton v-if="['pending','active','closing'].includes(row.event_status)" link type="primary" :disabled="changing" @click="transition(row.id, row.title, row.event_status === 'pending' ? 'activate' : row.event_status === 'active' ? 'request-close' : 'close')">{{ row.event_status === 'pending' ? '激活' : row.event_status === 'active' ? '请求关闭' : '关闭' }}</ElButton><ElButton v-if="['pending','active','closing'].includes(row.event_status)" link type="danger" :disabled="changing" @click="transition(row.id, row.title, 'invalidate')">作废</ElButton></template></template></ElTableColumn></ElTable><ElPagination v-model:current-page="page" :total="filtered.length" :page-size="10" layout="prev, pager, next" />
  </section><ElDialog v-model="editorOpen" :title="editing ? '编辑道路事件' : '创建道路事件'" width="min(98vw, 1480px)" class="event-editor-dialog" :close-on-click-modal="false" :close-on-press-escape="!editorBusy" :show-close="!editorBusy" destroy-on-close align-center><EventEditor v-if="editorOpen" :key="editing?.id || 0" :event="editing" :initial-area="editing ? undefined : area" @saving="editorBusy=$event" @done="editorOpen = false" /></ElDialog>
</template>
