<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import EventScene from './EventScene.vue'
import EventWorkflow from './EventWorkflow.vue'
import EventEvidence from './EventEvidence.vue'
import RelatedAlarms from './RelatedAlarms.vue'
import ActivityHistory from './ActivityHistory.vue'
import { ElAlert, ElDescriptions, ElDescriptionsItem, ElTimeline, ElTimelineItem } from 'element-plus'
import { data } from '../services/data'
import { api, allPages } from '../services/api'
import { label, formatTime } from '../services/labels'
import type { EventHistory, RoadEvent } from '../types'
const props = defineProps<{ id: number }>()
const timelineVersion = computed(() => [data.events.find(row => row.id === props.id)?.updated_at,
  ...data.operations.filter(row => row.event_id === props.id).map(row => row.revision),
  ...data.tasks.filter(row => row.event_id === props.id).map(row => row.revision),
  ...data.alarms.filter(row => row.event_id === props.id).map(row => row.revision)].join(':'))
const detail = ref<RoadEvent>(); const history = ref<EventHistory[]>([]); const error = ref(''); const loading = ref(false)
let request: AbortController | undefined
watch(() => [props.id, data.events.find(event => event.id === props.id)] as const, async ([id]) => {
  request?.abort(); const controller = new AbortController(); request = controller
  if (detail.value?.id !== id) { detail.value = undefined; history.value = [] }
  error.value = ''; loading.value = true
  try {
    const [event, rows] = await Promise.all([api<RoadEvent>(`/api/v1/events/${id}`, { signal: controller.signal }), allPages<EventHistory>(`/api/v1/events/${id}/history`, controller.signal)])
    if (request === controller && !controller.signal.aborted) { detail.value = event; history.value = rows }
  } catch (e) { if (!controller.signal.aborted) error.value = e instanceof Error ? e.message : '详情加载失败' }
  finally { if (request === controller) loading.value = false }
}, { immediate: true })
onUnmounted(() => request?.abort())
</script>
<template>
  <p v-if="loading" class="muted" role="status">正在加载事件详情…</p><ElAlert v-if="error" :title="error" type="error" :closable="false" />
  <template v-if="detail"><h2>{{ detail.title }}</h2><p class="muted">{{ detail.event_code }}</p>
  <EventScene :key="detail.id" :event="detail" /><ElDescriptions :column="1" border><ElDescriptionsItem label="类型">{{ label(detail.event_type) }}</ElDescriptionsItem><ElDescriptionsItem label="状态">{{ label(detail.event_status) }}</ElDescriptionsItem><ElDescriptionsItem label="风险等级">{{ label(detail.severity) }}</ElDescriptionsItem><ElDescriptionsItem label="事件位置">经度 {{ detail.location.coordinates[0] }}<br>纬度 {{ detail.location.coordinates[1] }}<small class="block muted">WGS84 · EPSG:4326</small></ElDescriptionsItem><ElDescriptionsItem label="道路">{{ detail.road_name || '未填写' }}</ElDescriptionsItem><ElDescriptionsItem label="说明">{{ detail.description || '暂无说明' }}</ElDescriptionsItem></ElDescriptions>
  <p class="muted">上报来源：{{ detail.source === 'worker' ? '作业人员 / App' : detail.source === 'manual' ? '人工登记' : detail.source || '未标注' }} · 车道：{{ detail.lane ?? '未登记' }}</p>
  <EventWorkflow :event="detail" :unavailable="loading || !!error" /><EventEvidence :event-id="detail.id" /><RelatedAlarms :event-id="id" /><h3>事件处理历史</h3><ElTimeline><ElTimelineItem v-for="entry in history" :key="entry.id" :timestamp="formatTime(entry.created_at)"><strong>{{ label(entry.action) }}</strong><p>{{ label(entry.old_status) }} → {{ label(entry.new_status) }}</p><p class="muted">{{ entry.description }}</p></ElTimelineItem></ElTimeline><p v-if="!history.length" class="muted">暂无处理历史</p><ActivityHistory scope="event" :id="id" :version="timelineVersion" /></template>
</template>
