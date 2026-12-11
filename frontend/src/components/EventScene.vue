<script setup lang="ts">
import EventMapLegend from './EventMapLegend.vue'
import { computed, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import RiskMap from './RiskMap.vue'
import MapWorkspace from './MapWorkspace.vue'
import MapTracks from './MapTracks.vue'
import { data } from '../services/data'
import { navigate } from '../router'
import { label } from '../services/labels'
import { taskLabels } from '../services/triangle'
import { coneStates } from '../services/cones'
import { alarmMarkers } from '../services/map-alarms'
import type { Marker } from '../map/adapter'
import type { MapGeometry } from '../map/geometry'
import type { RoadEvent } from '../types'
const props=defineProps<{event:RoadEvent}>()
const map=ref<InstanceType<typeof RiskMap>>()
const focus=ref<Marker | undefined>({id:props.event.id,kind:'event',label:props.event.title,eventType:props.event.event_type,position:props.event.location.coordinates,status:label(props.event.event_status),zoom:16})
function locateEvent() { focus.value={id:props.event.id,kind:'event',label:props.event.title,eventType:props.event.event_type,position:props.event.location.coordinates,status:label(props.event.event_status),zoom:17} }
watch(() => [props.event.id, ...props.event.location.coordinates], locateEvent)
function overview() { focus.value=undefined; map.value?.fitBounds() }
const tracks=ref<MapGeometry[]>([])
const tasks=computed(()=>data.tasks.filter(t=>t.event_id===props.event.id))
const operations=computed(()=>data.operations.filter(o=>o.event_id===props.event.id))
const markers=computed<Marker[]>(()=>{
  const points:Marker[]=[{id:props.event.id,kind:'event',label:props.event.title,eventType:props.event.event_type,position:props.event.location.coordinates,status:label(props.event.event_status)}]
  const ids=new Set([...tasks.value.map(t=>t.device_id),...operations.value.flatMap(o=>o.members.map(m=>m.device_id))])
  for(const device of data.devices.filter(d=>ids.has(d.id))) {const current=data.statuses.get(device.id)?.current_position;if(current)points.push({id:device.id,kind:device.device_type,label:device.name+' · 当前位置',position:current.coordinates,status:label(data.statuses.get(device.id)?.online_status)})}
  for(const task of tasks.value) {points.push({id:task.id,kind:'task_target',label:task.task_code+' · 任务目标',position:task.target_position.coordinates,status:taskLabels[task.task_status]||task.task_status});if(task.actual_position)points.push({id:task.id,kind:'task_actual',label:task.task_code+' · 确认布设位置',position:task.actual_position.coordinates,status:taskLabels[task.task_status]||task.task_status})}
  for(const operation of operations.value)for(const member of operation.members)if(member.parked_position)points.push({id:member.id,kind:'cone_parked',label:operation.name+` · 驻车点 ${member.sequence_no}`,position:member.parked_position.coordinates,status:coneStates[member.device_operation_status]||member.device_operation_status})
  return [...points,...alarmMarkers(data.alarms.filter(a=>a.event_id===props.event.id),data.statuses,data.events)]
})
const shapes=computed<MapGeometry[]>(()=>[...tracks.value,...operations.value.filter(o=>o.actual_geometry).map(o=>({id:`event-cone-${o.id}`,kind:'actual' as const,label:o.name+' · 实际作业区域',geometry:o.actual_geometry!}))])
</script>
<template><section class="event-scene"><MapWorkspace title="事件位置与现场设施" :subtitle="event.road_name || event.title" return-label="返回事件详情"><template #actions><ElButton native-type="button" @click="locateEvent">定位事件</ElButton><ElButton native-type="button" @click="overview">查看全部设施</ElButton></template><MapTracks :event-id="event.id" @change="tracks=$event" /><div class="scene-map-canvas"><RiskMap ref="map" :key="event.id" :markers="markers" :focus="focus" :geometries="shapes" /></div><p class="map-summary">默认定位事件现场；可切换全部设施视野或放大地图查看道路细节。</p></MapWorkspace><div class="map-legend"><EventMapLegend /><span><i class="dot danger"></i>待处理告警</span><span>△ 三角牌 · M 主锥桶 · S 从锥桶</span><span>⚑ 独立驻车确认点</span><span><i class="geometry-key"></i>实际作业区域</span><span><i class="geometry-key track"></i>主锥桶实际轨迹</span><span><i class="geometry-key history"></i>设备历史轨迹</span></div><p class="muted">当前设备点与历史驻车、确认布设位置分别展示；已结束作业的区域是历史结果。</p><h3>关联三角牌任务</h3><p v-if="!tasks.length" class="muted">暂无关联三角牌任务。</p><div v-for="task in tasks" :key="task.id" class="association-row"><span>{{ task.task_code }} · {{ taskLabels[task.task_status] }}</span><a :href="`/triangle-tasks/${task.id}`" @click.prevent="navigate(`/triangle-tasks/${task.id}`)">任务详情 →</a><a :href="`/devices/${task.device_id}`" @click.prevent="navigate(`/devices/${task.device_id}`)">设备详情 →</a></div><h3>关联锥桶作业</h3><p v-if="!operations.length" class="muted">暂无关联锥桶作业。</p><div v-for="operation in operations" :key="operation.id" class="association-row"><span>{{ operation.name }} · {{ coneStates[operation.operation_status] }}</span><a :href="`/cone-operations/${operation.id}`" @click.prevent="navigate(`/cone-operations/${operation.id}`)">作业详情 →</a></div></section></template>
