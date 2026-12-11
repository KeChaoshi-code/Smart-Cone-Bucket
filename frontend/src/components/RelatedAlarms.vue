<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElButton, ElTag } from 'element-plus'
import { data, refresh } from '../services/data'
import { alarmLabels } from '../services/history'
import { formatTime, label } from '../services/labels'
import { navigate } from '../router'
const props=defineProps<{deviceId?:number; eventId?:number; operationId?:number}>()
const all=ref(false)
const rows=computed(()=>data.alarms.filter(a=>(props.deviceId===undefined || a.device_id===props.deviceId) && (props.eventId===undefined || a.event_id===props.eventId) && (props.operationId===undefined || a.cone_operation_id===props.operationId) && (all.value || ['open','acknowledged'].includes(a.status))))
</script>
<template><section class="related-alarms"><header class="panel-heading"><h3>关联告警 · {{ rows.length }}</h3><div><ElButton text @click="all=!all">{{ all ? '仅看待处理' : '包含历史告警' }}</ElButton><ElButton text @click="navigate('/alarms')">告警中心 →</ElButton></div></header><p v-if="data.loading && !data.updatedAt" role="status">正在读取告警…</p><div v-for="alarm in rows.slice(0,20)" :key="alarm.id" class="related-alarm"><div><strong>{{ alarm.title }}</strong><p class="muted">{{ alarm.alarm_code }} · {{ formatTime(alarm.created_at) }}</p><p v-if="alarm.description">{{ alarm.description }}</p></div><ElTag :type="['open','acknowledged'].includes(alarm.status)?'danger':'info'">{{ label(alarm.severity) }} · {{ alarmLabels[alarm.status] }}</ElTag></div><p v-if="rows.length>20" class="muted">显示前 20 条，请前往告警中心查看全部。</p><p v-if="!rows.length && data.updatedAt" class="muted">{{ data.error ? '当前告警数据可能不完整，请刷新重试。' : '暂无符合条件的关联告警。' }}</p><ElButton v-if="data.error" :loading="data.loading" @click="refresh">重新读取</ElButton></section></template>
