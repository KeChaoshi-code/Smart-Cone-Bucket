<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElButton, ElDialog, ElInput, ElMessage, ElOption, ElPagination, ElSelect, ElTable, ElTableColumn, ElTag } from 'element-plus'
import DeviceEditor from '../components/DeviceEditor.vue'
import DeviceRegistration from '../components/DeviceRegistration.vue'
import DeviceTrack from '../components/DeviceTrack.vue'
import type { Device } from '../types'
import { navigate,routeQuery } from '../router'
import { session } from '../services/auth'
import { data } from '../services/data'
import { formatTime, label } from '../services/labels'
import { validCoordinate } from '../map/projection'
defineProps<{ embedded?: boolean }>()
const editing = ref<Device>()
const historyId = ref<number>()
function editDevice(id: number) { editing.value = data.devices.find(device => device.id === id) }
const search = ref(''); const kind = ref(''); const page = ref(1); const open = ref(false); const saving = ref(false)
const unlocated = ref(false)
watch(routeQuery,query=>{unlocated.value=query.get('view')==='unlocated';page.value=1},{immediate:true})
const filtered = computed(() => data.devices.filter(d => { const point=data.statuses.get(d.id)?.current_position; return (!unlocated.value || (d.enabled && (!point || !validCoordinate(point.coordinates)))) && (!kind.value || d.device_type === kind.value) && `${d.device_code} ${d.name}`.toLowerCase().includes(search.value.toLowerCase()) }))
const rows = computed(() => filtered.value.slice((page.value - 1) * 10, page.value * 10))
watch(() => filtered.value.length, length => { page.value = Math.min(page.value, Math.max(1, Math.ceil(length / 10))) })
function registered() { open.value = false; ElMessage.success('设备已登记') }
</script>
<template>
  <section class="page-heading" :class="{'center-actions':embedded}"><div v-if="!embedded"><p class="eyebrow">警示设施接入</p><h1>设备管理</h1><p class="muted">统一查看警示设施的接入与工作状态。</p></div><ElButton v-if="session?.user.role === 'admin'" type="primary" @click="open = true">登记设备</ElButton></section>
  <section class="panel"><div class="table-tools"><ElInput v-model="search" placeholder="搜索设备编号或名称" clearable @input="page = 1" aria-label="搜索设备" /><ElSelect v-model="kind" placeholder="全部设备类型" clearable @change="page = 1" aria-label="筛选设备类型"><ElOption v-for="type in ['triangle','master_cone','slave_cone']" :key="type" :value="type" :label="label(type)" /></ElSelect><ElButton v-if="unlocated" @click="unlocated=false">显示全部设备</ElButton><span class="muted">{{ unlocated ? '暂无位置的启用设备 · ' : '' }}共 {{ filtered.length }} 台</span></div>
    <ElTable :data="rows" empty-text="暂无匹配设备"><ElTableColumn prop="device_code" label="设备编号" min-width="165" /><ElTableColumn prop="name" label="名称" min-width="145" /><ElTableColumn label="类型" min-width="115"><template #default="{row}">{{ label(row.device_type) }}</template></ElTableColumn><ElTableColumn label="在线状态" min-width="100"><template #default="{row}"><ElTag :type="row.enabled && data.statuses.get(row.id)?.online_status === 'online' ? 'success' : 'info'">{{ row.enabled ? label(data.statuses.get(row.id)?.online_status || 'unknown') : '已停用' }}</ElTag></template></ElTableColumn><ElTableColumn label="工作状态" min-width="110"><template #default="{row}">{{ label(data.statuses.get(row.id)?.work_status || 'unknown') }}</template></ElTableColumn><ElTableColumn label="电量" width="80"><template #default="{row}">{{ data.statuses.get(row.id)?.battery == null ? '未上报' : `${data.statuses.get(row.id)?.battery}%` }}</template></ElTableColumn><ElTableColumn label="最后心跳" min-width="170"><template #default="{row}">{{ formatTime(data.statuses.get(row.id)?.last_heartbeat_at) }}</template></ElTableColumn><ElTableColumn label="启用" width="80"><template #default="{row}">{{ row.enabled ? '启用' : '停用' }}</template></ElTableColumn><ElTableColumn label="详情" width="90"><template #default="{row}"><ElButton link type="primary" @click="navigate(`/devices/${row.id}`)">查看</ElButton></template></ElTableColumn><ElTableColumn v-if="session?.user.role === 'admin'" label="管理" min-width="140"><template #default="{row}"><ElButton link @click="editDevice(row.id)">编辑 / 凭证</ElButton></template></ElTableColumn></ElTable>
    <ElPagination v-model:current-page="page" :total="filtered.length" :page-size="10" layout="prev, pager, next" />
  </section>
  <section class="panel"><label>查询设备历史轨迹<select v-model.number="historyId" aria-label="选择历史设备"><option :value="undefined">请选择设备</option><option v-for="device in data.devices" :key="device.id" :value="device.id">{{ device.device_code }} · {{ device.name }}</option></select></label><DeviceTrack v-if="historyId" :key="historyId" :device-id="historyId" /></section>
  <ElDialog :model-value="!!editing" title="设备管理" width="min(92vw, 520px)" destroy-on-close @close="editing = undefined"><DeviceEditor v-if="editing" :key="editing.id" :device="editing" @done="editing = undefined" /></ElDialog>
  <ElDialog v-model="open" title="登记警示设备" width="min(92vw, 480px)" destroy-on-close :close-on-click-modal="!saving" :close-on-press-escape="!saving" :show-close="!saving"><DeviceRegistration v-if="open" @saving="saving = $event" @created="registered" /></ElDialog>
</template>
