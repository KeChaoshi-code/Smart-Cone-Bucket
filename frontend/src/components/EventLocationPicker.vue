<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import RiskMap from './RiskMap.vue'
import MapSearch from './MapSearch.vue'
import UiIcon from './UiIcon.vue'
import MapWorkspace from './MapWorkspace.vue'
import { data } from '../services/data'
import type { SearchArea } from '../map/search-area'
import type { Marker } from '../map/adapter'
import type { Coordinate } from '../map/projection'
import { validCoordinate } from '../map/projection'
const props = defineProps<{ modelValue?: Coordinate; purpose?: 'event' | 'task'; eventType?: string; reference?: Coordinate; initialArea?: SearchArea; disabled?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [position: Coordinate | undefined] }>()
const area = ref<SearchArea | undefined>(props.initialArea), searchBox = ref<InstanceType<typeof MapSearch>>()
const selectedLabel = computed(() => props.purpose === 'task' ? '已选任务目标点' : '已选事件位置')
const focus = ref<Marker | undefined>(props.modelValue ? { id: -1, kind: props.purpose === 'task' ? 'task_target' : 'event', label: selectedLabel.value, eventType:props.eventType, position: props.modelValue, status: '本次标注' } : undefined)
watch(() => props.reference, point => { if (point && !props.modelValue) focus.value={id:-3,kind:'event',label:'关联事件现场',position:point,status:'位置参考',zoom:17} }, {immediate:true})
const markers = computed<Marker[]>(() => [
  ...data.devices.flatMap(device => {
    const position = data.statuses.get(device.id)?.current_position?.coordinates
    return position && validCoordinate(position) ? [{ id: device.id, kind: device.device_type, label: device.name, position, status: '现场参考位置' }] : []
  }),
  ...(props.reference ? [{id:-3,kind:'event' as const,label:'关联事件现场',position:props.reference,status:'关联事件位置'}] : []),
  ...(props.modelValue ? [{ id: -1, kind: (props.purpose === 'task' ? 'task_target' : 'event') as Marker['kind'], label: selectedLabel.value, eventType:props.eventType, position: props.modelValue, status: '本次标注' }] : []),
])
function changeArea(value?: SearchArea) { area.value = value; focus.value = undefined }
function pick(point: Coordinate) {
  if (props.disabled || !validCoordinate(point)) return
  searchBox.value?.cancel()
  emit('update:modelValue', [Number(point[0].toFixed(8)), Number(point[1].toFixed(8))])
  focus.value = undefined
}
function clear() { if (props.disabled) return; searchBox.value?.cancel(); focus.value = undefined; emit('update:modelValue', undefined) }
function locateSelection() {
  if (props.modelValue) focus.value = {id:-1,kind:props.purpose === 'task' ? 'task_target' : 'event',label:selectedLabel.value,position:props.modelValue,status:'本次标注',zoom:18}
}
</script>
<template>
  <section class="event-location-picker">
    <MapWorkspace :title="purpose === 'task' ? '选择本次计划布设的位置' : '先在地图上确定事件位置'" :subtitle="purpose === 'task' ? '标注任务目标点' : '第 1 步 · 定位现场'" :disabled="disabled" :return-label="purpose === 'task' ? '返回任务信息' : '返回事件信息'" hint="标注和搜索视野会保留，返回后填写信息并保存。">
    <template #actions><ElButton v-if="modelValue" native-type="button" :disabled="disabled" @click="locateSelection">回到标注点</ElButton></template>
    <MapSearch ref="searchBox" :events="[]" :area="area" @area="changeArea" @reset="changeArea()" />
    <p class="location-picker-tip">搜索城市、道路或服务区后，放大地图点击现场位置。{{ purpose === 'task' ? '根据现场方案选择目标点，地图不自动推断安全布设位置。' : '定位地点不会自动保存，仍需确认标注点。' }}</p>
    <div class="location-picker-map"><RiskMap :markers="markers" :focus="focus" :area="area" pickable @pick="pick" /></div>
    <footer class="location-selection" :class="{'has-location':modelValue}"><UiIcon name="location" :size="20" /><div><strong>{{ modelValue ? selectedLabel : '等待你在地图上标注' }}</strong><span v-if="modelValue">{{ Math.abs(modelValue[0]).toFixed(6) }}° {{ modelValue[0] < 0 ? 'W' : 'E' }} / {{ Math.abs(modelValue[1]).toFixed(6) }}° {{ modelValue[1] < 0 ? 'S' : 'N' }}</span><span v-else>{{ purpose === 'task' ? '选好位置后返回填写任务信息' : '选好位置后返回填写事件信息' }}</span></div><ElButton v-if="modelValue" native-type="button" text :disabled="disabled" @click="clear">清除标注</ElButton></footer>
    </MapWorkspace>
  </section>
</template>
