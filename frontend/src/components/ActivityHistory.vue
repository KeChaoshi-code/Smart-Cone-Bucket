<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { ElAlert, ElButton, ElTimeline, ElTimelineItem } from 'element-plus'
import { api } from '../services/api'
import { historyLabels, alarmLabels } from '../services/history'
import { coneStates } from '../services/cones'
import { taskLabels } from '../services/triangle'
import { formatTime, label } from '../services/labels'
import type { TaskHistoryEntry, TimelineEntry } from '../types'
const props = defineProps<{ scope: 'event' | 'triangle'; id: number; version?: string | number }>()
const rows = ref<(TaskHistoryEntry | TimelineEntry)[]>([]); const error = ref(''); const loading = ref(false); const page = ref(0)
let request: AbortController | undefined; let timer: ReturnType<typeof setTimeout> | undefined
const stateLabel = (value: string | null) => value ? alarmLabels[value] || taskLabels[value] || coneStates[value] || label(value) : '无'
async function load(next = page.value) {
  request?.abort(); const controller = new AbortController(); request = controller; loading.value = true; error.value = ''
  const path = props.scope === 'event' ? `events/${props.id}/timeline` : `triangle-tasks/${props.id}/history`
  try { const values = await api<(TaskHistoryEntry | TimelineEntry)[]>(`/api/v1/${path}?limit=50&offset=${next * 50}`, { signal: controller.signal }); if (!controller.signal.aborted) { rows.value = values; page.value = next } }
  catch (exception) { if (!controller.signal.aborted) error.value = exception instanceof Error ? exception.message : '历史读取失败' }
  finally { if (request === controller) loading.value = false }
}
watch(() => [props.scope, props.id], () => { request?.abort(); rows.value = []; page.value = 0; void load(0) }, { immediate: true })
watch(() => props.version, () => { if (!timer) timer = setTimeout(() => { timer = undefined; void load() }, 600) })
onUnmounted(() => { clearTimeout(timer); request?.abort() })
</script>
<template>
  <section><h3>{{ scope === 'event' ? '事件完整时间线' : '任务执行历史' }}</h3><p v-if="loading" class="muted" role="status">正在加载历史记录…</p><ElAlert v-if="error" :title="error" type="error" :closable="false" />
    <ElTimeline><ElTimelineItem v-for="entry in rows" :key="entry.id" :timestamp="formatTime('occurred_at' in entry ? entry.occurred_at : entry.created_at)"><strong>{{ historyLabels[entry.action] || label(entry.action) }}</strong><p v-if="entry.old_status || entry.new_status">{{ stateLabel(entry.old_status) }} → {{ stateLabel(entry.new_status) }}</p><p class="muted">{{ entry.actor_type === 'web' ? '授权用户' : entry.actor_type === 'device' ? '设备' : entry.actor_type === 'system' ? '系统规则' : '历史来源未记录' }} {{ entry.actor_id ?? '' }}<span v-if="'device_id' in entry && entry.device_id"> · 设备 {{ entry.device_id }}</span></p><p v-if="entry.description">{{ entry.description }}</p></ElTimelineItem></ElTimeline><p v-if="!rows.length && !loading" class="muted">暂无历史条目；不会从当前快照虚构过去操作。</p>
    <div class="map-toolbar"><ElButton :disabled="loading || page === 0" @click="load(page - 1)">上一页</ElButton><span>第 {{ page + 1 }} 页</span><ElButton :disabled="loading || rows.length < 50" @click="load(page + 1)">下一页</ElButton><ElButton :loading="loading" @click="load()">刷新历史</ElButton></div>
  </section>
</template>
