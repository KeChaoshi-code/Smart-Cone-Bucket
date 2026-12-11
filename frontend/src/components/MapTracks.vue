<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ElAlert, ElButton } from 'element-plus'
import { trackGeometry, trackTimeQuery } from '../services/track-layer'
import { api } from '../services/api'
import { data } from '../services/data'
import type { PositionSample } from '../types'
import type { MapGeometry } from '../map/geometry'
const props=defineProps<{eventId?:number}>()
const emit=defineEmits<{change:[shapes:MapGeometry[]]}>()
const operations=computed(()=>data.operations.filter(o=>props.eventId===undefined || o.event_id===props.eventId))
const devices=computed(()=>props.eventId===undefined ? data.devices : data.devices.filter(d=>operations.value.some(o=>o.members.some(m=>m.device_id===d.id)) || data.tasks.some(t=>t.event_id===props.eventId && t.device_id===d.id)))
const operationId=ref<number>();const deviceId=ref<number>();const loading=ref(false);const error=ref('');const limited=ref(false)
function localTime(time:number) { const date=new Date(time);return new Date(time-date.getTimezoneOffset()*60000).toISOString().slice(0,16) }
const start=ref(localTime(Date.now()-3600000));const end=ref(localTime(Date.now()))
let request:AbortController|undefined;let timer:ReturnType<typeof setTimeout>|undefined
async function load() {
  request?.abort();const controller=new AbortController();request=controller;error.value='';limited.value=false;emit('change',[])
  if (!operationId.value && !deviceId.value) {loading.value=false;return}
  loading.value=true
  try {
    let historyPath:string|undefined
    if(deviceId.value) {
      historyPath=`/api/v1/devices/${deviceId.value}/positions?${trackTimeQuery(start.value,end.value)}`
    }
    const [master,history]=await Promise.all([
      operationId.value ? api<PositionSample[]>(`/api/v1/cone-operations/${operationId.value}/master-track?limit=1000`,{signal:controller.signal}) : Promise.resolve([]),
      historyPath ? api<PositionSample[]>(historyPath,{signal:controller.signal}) : Promise.resolve([]),
    ])
    if(controller.signal.aborted) return
    limited.value=master.length===1000 || history.length===1000
    const shapes:MapGeometry[]=[]
    const masterShape=trackGeometry(master,'selected-master-track','track')
    const historyShape=trackGeometry(history,'selected-device-history','history',true)
    if(masterShape)shapes.push(masterShape)
    if(historyShape)shapes.push(historyShape)
    emit('change',shapes)
    if(!shapes.length) error.value='所选范围不足两个实测采样点，暂不能形成轨迹线。'
  } catch(e) {if(!controller.signal.aborted)error.value=e instanceof Error?e.message:'轨迹加载失败'}
  finally {if(request===controller)loading.value=false}
}
watch(()=>props.eventId,()=>{operationId.value=undefined;deviceId.value=undefined;void load()})
watch([operationId,deviceId],()=>void load())
watch(()=>operationId.value ? data.statuses.get(operations.value.find(o=>o.id===operationId.value)?.master_device_id ?? 0)?.position_recorded_at : null,()=>{if(!timer)timer=setTimeout(()=>{timer=undefined;void load()},1000)})
onUnmounted(()=>{request?.abort();clearTimeout(timer)})
</script>
<template><div class="track-layer-controls"><label>主锥桶实际轨迹<select v-model.number="operationId"><option :value="undefined">隐藏轨迹</option><option v-for="operation in operations" :key="operation.id" :value="operation.id">{{ operation.name }}</option></select></label><label>设备历史轨迹<select v-model.number="deviceId"><option :value="undefined">隐藏历史</option><option v-for="device in devices" :key="device.id" :value="device.id">{{ device.name }} · {{ device.device_code }}</option></select></label><template v-if="deviceId"><label>起始时间<input v-model="start" type="datetime-local"></label><label>结束时间<input v-model="end" type="datetime-local"></label></template><ElButton :loading="loading" @click="load">刷新轨迹</ElButton></div><p v-if="loading" class="muted" role="status">正在读取实测轨迹…</p><ElAlert v-if="error" :title="error" type="warning" :closable="false" /><ElAlert v-if="limited" title="轨迹达到 1000 点上限，仅显示部分采样；历史轨迹可缩小时间范围查询。" type="warning" :closable="false" /></template>
