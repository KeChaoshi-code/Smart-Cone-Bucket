<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { ElButton, ElDialog, ElMessage, ElMessageBox } from 'element-plus'
import EventEditor from './EventEditor.vue'
import { data, applyRealtime, refresh } from '../services/data'
import { api } from '../services/api'
import { session } from '../services/auth'
import { navigate } from '../router'
import { label } from '../services/labels'
import type { RoadEvent } from '../types'
const props = defineProps<{ event: RoadEvent; unavailable?: boolean }>()
const busy = ref(false), editing = ref(false)
const editorBusy = ref(false)
let alive = true
onUnmounted(() => { alive = false })
const canWrite = computed(()=>session.value?.user.role==='admin'||session.value?.user.role==='operator')
const terminal = computed(()=>['closed','invalid'].includes(props.event.event_status))
const currentAction = computed(()=>({pending:'activate',active:'request-close',closing:'close'}[props.event.event_status]))
const instructions: Record<string,string> = {
  pending:'确认现场信息后激活事件，再按现场方案安排警示设施。',
  active:'跟踪现场任务与告警。设施回收、现场风险解除后可申请关闭。',
  closing:'复核现场结果并关闭事件，完整历史记录会保留。',
  closed:'事件已关闭，可继续查看设施结果、告警与处置历史。',
  invalid:'事件已作废，历史记录保留用于追溯。',
}
const running = computed(()=>data.tasks.filter(t=>t.event_id===props.event.id&&!['completed','rejected','aborted','failed'].includes(t.task_status)).length+data.operations.filter(o=>o.event_id===props.event.id&&!['completed','failed','aborted'].includes(o.operation_status)).length)
async function transition(action: string) {
  if (busy.value || !alive || props.unavailable || !canWrite.value) return
  busy.value=true
  const event=props.event
  try {
    await ElMessageBox.confirm(`对「${event.title}」执行${label(action)}？${running.value ? `仍有 ${running.value} 项关联任务或作业未结束，请确认现场情况。` : ''}`, '事件处置', {confirmButtonText:'确认',cancelButtonText:'取消',type:'warning'})
  } catch {busy.value=false;return}
  if (!alive) {busy.value=false;return}
  try {
    const result=await api<RoadEvent>(`/api/v1/events/${event.id}/${action}`,{method:'POST',body:JSON.stringify({description:'事件详情页登记处置结果'})})
    applyRealtime({type:'event_status_changed',timestamp:result.updated_at,data:{event:result}})
    ElMessage.success('事件状态已更新');await refresh()
  } catch(error) {ElMessage.error(error instanceof Error?error.message:'处置失败')}
  finally {busy.value=false}
}
</script>
<template>
  <section class="event-workflow"><header><span class="eyebrow">下一步处置</span><strong>{{ label(event.event_status) }}</strong></header><p>{{ instructions[event.event_status] || '查看现场情况与处置记录。' }}</p>
    <div class="workflow-actions" v-if="canWrite"><ElButton v-if="currentAction" type="primary" :disabled="busy || unavailable" @click="transition(currentAction)">{{ label(currentAction) }}</ElButton><template v-if="!terminal"><ElButton :disabled="busy || unavailable" @click="editing=true">编辑事件</ElButton><ElButton :disabled="busy || unavailable" @click="navigate(`/triangle-tasks?create=1&event_id=${event.id}`)">创建三角牌任务</ElButton><ElButton :disabled="busy || unavailable" @click="navigate(`/cone-operations?create=1&event_id=${event.id}`)">创建锥桶作业</ElButton><ElButton text type="danger" :disabled="busy || unavailable" @click="transition('invalidate')">作废事件</ElButton></template></div><span v-else class="muted">当前账号可查看现场进展与处置记录。</span>
    <ElDialog v-model="editing" title="编辑道路事件" width="min(98vw,1480px)" class="event-editor-dialog" :close-on-click-modal="false" :close-on-press-escape="!editorBusy" :show-close="!editorBusy" destroy-on-close align-center><EventEditor v-if="editing" :event="event" @saving="editorBusy=$event" @done="editing=false" /></ElDialog>
  </section>
</template>
