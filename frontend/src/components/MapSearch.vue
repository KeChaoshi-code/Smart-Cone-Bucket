<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus'
import type { RoadEvent } from '../types'
import type { Marker } from '../map/adapter'
import { amapKey, searchLocations } from '../map/amap-sdk'
import { matchesEvent } from '../map/search-area'
import type { SearchArea } from '../map/search-area'
const props = defineProps<{ events: readonly RoadEvent[]; area?: SearchArea }>()
const emit = defineEmits<{ area: [value: SearchArea | undefined]; focus: [marker: Marker]; reset: [] }>()
const keyword = ref(''), searching = ref(false), message = ref(''), open = ref(false)
const locations = ref<SearchArea[]>([])
const local = computed(() => keyword.value.trim() ? props.events.filter(event => matchesEvent(event, keyword.value)).slice(0,8) : [])
let generation = 0
function cancel() { generation++; searching.value = false; locations.value = []; message.value = ''; open.value = false }
watch(keyword, () => { cancel(); open.value = !!keyword.value.trim() }, { flush: 'sync' })
onUnmounted(cancel)
async function search() {
  if (searching.value || !keyword.value.trim()) return
  const run = ++generation; open.value = true; searching.value = true; message.value = ''
  if (!amapKey()) { searching.value = false; message.value = '城市、道路和服务区搜索需先配置高德；仍可搜索平台事件。'; return }
  try {
    const items = await searchLocations(keyword.value.trim(), props.area?.kind === 'city' ? props.area.name : undefined)
    if (run !== generation) return
    locations.value = items
    if (!items.length) message.value = '没有找到地点，请补充城市、道路或服务区名称。'
  } catch { if (run === generation) message.value = '地点查询暂不可用，请检查地图配置或稍后重试。' }
  finally { if (run === generation) searching.value = false }
}
function choose(area: SearchArea) { cancel(); emit('area', area) }
function chooseEvent(event: RoadEvent) {
  cancel(); emit('area', undefined)
  emit('focus', { id: event.id, label: event.title, eventType: event.event_type, kind: 'event', position: event.location.coordinates, status: '已定位事件' })
}
function reset() { keyword.value = ''; cancel(); emit('area', undefined); emit('reset') }
function escape(event: KeyboardEvent) { if (open.value) { event.stopPropagation(); cancel() } }
defineExpose({ cancel })
</script>
<template>
  <section class="map-search" aria-label="搜索地图位置和道路事件" @keydown.esc="escape">
    <div class="map-search-form" role="search"><ElInput v-model="keyword" clearable maxlength="120" placeholder="搜索城市、道路、服务区或事件" aria-label="搜索城市、道路、服务区或事件" @keyup.enter.stop.prevent="search" @keydown.enter.prevent @focus="open=!!keyword.trim()" /><ElButton native-type="button" type="primary" :loading="searching" @click="search">搜索定位</ElButton><ElButton v-if="area" native-type="button" @click="reset">全部区域</ElButton></div>
    <div v-if="open" class="map-search-results">
      <header><span>{{ searching ? '正在查找地图位置…' : '搜索结果' }}</span><button type="button" @click="cancel" aria-label="关闭搜索结果">×</button></header>
      <p v-if="local.length" class="search-group-title">平台道路事件</p><button v-for="event in local" :key="`event-${event.id}`" type="button" @click="chooseEvent(event)"><strong>{{ event.title }}</strong><span>{{ event.event_code }} · {{ event.road_name || '查看事故位置' }}</span></button>
      <p v-if="locations.length" class="search-group-title">城市与具体地点</p><button v-for="place in locations" :key="`${place.kind}-${place.id}`" type="button" @click="choose(place)"><strong>{{ place.name }}<em>{{ place.kind === 'city' ? '行政区' : '地点' }}</em></strong><span>{{ place.address || '定位地点并查看附近事件' }}</span></button>
      <p v-if="message" class="search-message" role="status">{{ message }}</p><p v-if="!searching && !locations.length && !local.length && !message" class="search-message">按回车或点击搜索，查找城市、道路与服务区。</p>
    </div>
    <div v-if="area" class="search-area-summary"><strong>{{ area.name }}</strong><template v-if="area.kind==='place'"><span>附近</span><ElSelect :teleported="false" :model-value="area.radiusM ?? 2000" aria-label="地点附近事件范围" @change="emit('area',{...area,radiusM:$event})"><ElOption v-for="radius in [500,2000,5000,20000]" :key="radius" :value="radius" :label="radius < 1000 ? `${radius} 米` : `${radius/1000} 公里`" /></ElSelect></template><span v-else>按行政区边界筛选</span><small>仅显示平台已记录的事件和设备</small></div>
  </section>
</template>
