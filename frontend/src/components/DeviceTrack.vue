<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ElAlert, ElButton } from 'element-plus'
import RiskMap from './RiskMap.vue'
import { api } from '../services/api'
import { data } from '../services/data'
import { formatTime, label } from '../services/labels'
import type { PositionSample } from '../types'
import type { Marker } from '../map/adapter'
import type { MapGeometry } from '../map/geometry'
const props = defineProps<{ deviceId: number; startTime?: string | null; endTime?: string | null }>()
function localTime(value: string) { const date = new Date(value); return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 23) }
const start = ref(localTime(props.startTime || new Date(Date.now() - 3600000).toISOString())); const end = ref(localTime(props.endTime || new Date().toISOString()))
const samples = ref<PositionSample[]>([]); const loading = ref(false); const error = ref(''); const generation = ref(0); let request: AbortController | undefined
async function load() {
  request?.abort(); const controller = new AbortController(); request = controller; loading.value = true; error.value = ''
  try {
    const lower = new Date(start.value); const upper = new Date(end.value)
    if (!Number.isFinite(lower.getTime()) || !Number.isFinite(upper.getTime()) || lower > upper) throw new Error('请选择有效的开始和结束时间')
    const lowerValue = props.startTime && start.value === localTime(props.startTime) ? props.startTime : lower.toISOString()
    const upperValue = props.endTime && end.value === localTime(props.endTime) ? props.endTime : upper.toISOString()
    const params = new URLSearchParams({ start_time: lowerValue, end_time: upperValue, limit: '1000' })
    const values = await api<PositionSample[]>(`/api/v1/devices/${props.deviceId}/positions?${params}`, { signal: controller.signal })
    if (!controller.signal.aborted) { samples.value = [...values].reverse(); generation.value++ }
  } catch (exception) { if (!controller.signal.aborted) error.value = exception instanceof Error ? exception.message : '轨迹读取失败' }
  finally { if (request === controller) loading.value = false }
}
watch(() => [props.deviceId, props.startTime, props.endTime], () => { samples.value = []; start.value = localTime(props.startTime || new Date(Date.now() - 3600000).toISOString()); end.value = localTime(props.endTime || new Date().toISOString()); void load() }, { immediate: true })
onUnmounted(() => request?.abort())
const geometries = computed<MapGeometry[]>(() => samples.value.length >= 2 ? [{ id: 'device-history', kind: 'track', geometry: { type: 'LineString', coordinates: samples.value.map(row => row.position.coordinates) }, label: '设备历史轨迹' }] : [])
const markers = computed<Marker[]>(() => {
  const device = data.devices.find(row => row.id === props.deviceId); const current = data.statuses.get(props.deviceId)
  const result: Marker[] = []
  if (device && current?.current_position) result.push({ id: device.id, kind: device.device_type, label: '设备当前位置', position: current.current_position.coordinates, status: label(current.work_status) })
  const first = samples.value[0]; const last = samples.value.at(-1)
  if (first) result.push({ id: first.id, kind: 'task_target', label: '历史起始采样', position: first.position.coordinates, status: formatTime(first.recorded_at) })
  if (last && last.id !== first?.id) result.push({ id: last.id, kind: 'task_actual', label: '历史末尾采样', position: last.position.coordinates, status: formatTime(last.recorded_at) })
  return result
})
</script>
<template>
  <section class="map-panel"><h3>设备历史轨迹</h3><form class="map-toolbar" @submit.prevent="load"><label>开始时间<input v-model="start" type="datetime-local" step="0.001" required></label><label>结束时间<input v-model="end" type="datetime-local" step="0.001" required></label><ElButton native-type="submit" :loading="loading">查询轨迹</ElButton></form><ElAlert v-if="error" :title="error" type="error" :closable="false" />
    <p class="muted">共 {{ samples.length }} 个实际采样，最多返回时间窗内最近 1000 点。蓝色虚线为历史轨迹；起始、末尾与当前位置分别标注。</p><ElAlert v-if="samples.length === 1000" title="已达到采样上限，请缩小时间窗查看完整轨迹" type="warning" :closable="false" />
    <RiskMap :key="`${deviceId}-${generation}`" :markers="markers" :geometries="geometries" /><p v-if="!samples.length && !loading" class="muted">该时间窗没有历史采样。</p>
  </section>
</template>
