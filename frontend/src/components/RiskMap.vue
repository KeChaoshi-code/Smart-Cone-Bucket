<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { TileMapAdapter, markerKey } from '../map/adapter'
import type { MapAdapter, Marker } from '../map/adapter'
import type { MapGeometry } from '../map/geometry'
import type { Coordinate } from '../map/projection'
import { amapKey, loadAmap } from '../map/amap-sdk'
import { areaPoints } from '../map/search-area'
import type { SearchArea } from '../map/search-area'
const props = defineProps<{ markers: Marker[]; geometries?: MapGeometry[]; focus?: Marker; area?: SearchArea; pickable?: boolean }>()
const emit = defineEmits<{ select: [marker: Marker]; pick: [position: Coordinate]; provider: [name: string] }>()
const host = ref<HTMLElement>()
let adapter: MapAdapter | undefined
let disposed = false
let fitted = false
const provider = ref(amapKey() ? '正在加载地图' : '道路底图')
const mapError = ref('')
const renderedMarkers = computed<Marker[]>(() => [...props.markers, ...(props.area?.kind === 'place' ? [{id:-100,kind:'task_target' as const,label:props.area.name,position:props.area.position,status:'搜索地点中心'}] : [])].map(marker => ({...marker,selected:!!props.focus && markerKey(marker) === markerKey(props.focus)})))
let previous = new Map<string, Marker>()
let previousShapes = new Map<string, string>()
function sync() {
  if (!adapter) return
  const next = new Map<string, Marker>()
  for (const marker of renderedMarkers.value) {
    const key = markerKey(marker); next.set(key, {...marker,position:[...marker.position]})
    const old = previous.get(key)
    if (old && old.label === marker.label && old.kind === marker.kind && old.status === marker.status && old.eventType === marker.eventType && old.selected === marker.selected && old.position[0] === marker.position[0] && old.position[1] === marker.position[1]) continue
    if (marker.kind === 'event') adapter.addEventMarker(marker)
    else if (previous.has(key)) adapter.updateDeviceMarker(marker)
    else adapter.addDeviceMarker(marker)
  }
  for (const key of previous.keys()) if (!next.has(key)) adapter.removeMarker(key)
  const shapes = new Map<string, string>()
  for (const geometry of props.geometries ?? []) {
    const value = JSON.stringify(geometry); shapes.set(geometry.id, value)
    if (previousShapes.get(geometry.id) !== value) adapter.updateGeometry(geometry)
  }
  for (const id of previousShapes.keys()) if (!shapes.has(id)) adapter.removeGeometry(id)
  const first = !fitted && next.size + shapes.size > 0
  previous = next
  previousShapes = shapes
  if (first) { if (!props.area && !props.focus) adapter.fitBounds(); fitted = true }
}
onMounted(async () => {
  if (!host.value) return
  const selected = (marker: Marker) => { if (marker.id === -100) { if (props.pickable) emit('pick', marker.position); else adapter?.focusMarker(marker); return }; emit('select', marker); if (props.pickable) emit('pick', marker.position) }
  const pick = props.pickable ? (point: Coordinate) => emit('pick', point) : undefined
  if (amapKey()) {
    try {
      const sdk = await loadAmap()
      if (disposed || !host.value) return
      const { AMapAdapter } = await import('../map/amap-adapter')
      if (disposed || !host.value) return
      const amap = new AMapAdapter(host.value, sdk, selected, pick)
      adapter = amap; sync()
      if (!await amap.ready) throw new Error('地图未能加载完成')
      if (disposed) return
      provider.value = '高德地图'
    } catch {
      if (disposed || !host.value) return
      adapter?.destroy(); adapter = undefined; previous.clear(); previousShapes.clear(); fitted = false
      host.value.replaceChildren(); mapError.value = '高德底图暂不可用，已使用备用地图。'
    }
  }
  if (!adapter) { adapter = new TileMapAdapter(host.value, selected, import.meta.env.VITE_MAP_TILE_URL || undefined, pick); provider.value = '道路底图' }
  emit('provider', provider.value)
  sync()
  if (props.area) adapter.focusArea(areaPoints(props.area))
  if (props.focus) adapter.focusMarker(props.focus)
})
watch(renderedMarkers, sync, { deep: true })
watch(() => props.geometries, sync, { deep: true })
watch(() => props.focus, marker => { if (marker) adapter?.focusMarker(marker) })
watch(() => props.area, area => { adapter?.focusArea(area ? areaPoints(area) : undefined) }, { deep: true })
onUnmounted(() => { disposed = true; adapter?.destroy() })
defineExpose({ fitBounds: () => adapter?.fitBounds() })
</script>
<template><div class="risk-map" :class="{'is-pickable':pickable}" :data-provider="provider"><div ref="host" class="map-canvas" tabindex="0" role="region" :aria-label="pickable ? '事件位置地图，点击标注，方向键移动，加减键缩放，回车选择中心' : '道路风险地图，可用方向键移动、加减键缩放'"></div><span class="map-provider-badge">{{ provider }}</span><p v-if="mapError" class="map-provider-message" role="status">{{ mapError }}</p></div></template>
