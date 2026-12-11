<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElButton, ElDialog } from 'element-plus'
import { data } from '../services/data'
import { session } from '../services/auth'

const visible = ref(false)
const remembered = new Set<string>()
const identity = computed(() => session.value ? `risk-platform-guide:v1:${session.value.user.id}:${session.value.user.role}` : '')
watch(identity, key => {
  let known = remembered.has(key)
  try { known ||= !!key && localStorage.getItem(key) === 'acknowledged' } catch { /* In-memory acknowledgement remains available. */ }
  visible.value = !!key && !known
}, { immediate: true })
const steps = computed(() => [
  {
    title: '接入警示设施',
    text: session.value?.user.role === 'admin'
      ? '在设备中心登记设备并管理用户绑定，再到联调中心设置 App 绑定码、核对通信与回执。'
      : '在设备中心查看已接入设施的位置和状态；设备登记、账号绑定与交接请联系管理员。',
    done: data.devices.some(device => device.enabled && data.statuses.get(device.id)?.last_heartbeat_at),
  },
  {
    title: '核验道路事件',
    text: session.value?.user.role === 'viewer'
      ? '在风险地图和事件详情查看现场位置、图片、车道与处置阶段，关注已确认的道路风险。'
      : '在地图标注现场，或核对 App 上报的候选事件。确认图片、位置与车道后，再激活发布道路风险。',
    done: data.events.length > 0,
  },
  {
    title: '跟踪处置闭环',
    text: session.value?.user.role === 'viewer'
      ? '通过任务、作业、告警和事件时间线了解现场进展；设施回收与道路事件关闭分别记录。'
      : '核对任务、作业和告警记录，复核现场后关闭事件。设备执行结果以回执为准，任务完成不会自动关闭道路事件。',
    done: data.events.some(event => event.event_status === 'closed'),
  },
])
function acknowledge() {
  const key = identity.value
  if (key) {
    remembered.add(key)
    try { localStorage.setItem(key, 'acknowledged') } catch { /* Do not prevent closing when browser storage is unavailable. */ }
  }
  visible.value = false
}
function show() { if (session.value) visible.value = true }
defineExpose({ show })
</script>
<template>
  <ElDialog v-model="visible" title="欢迎使用智警领航" width="min(92vw, 800px)" style="max-height: 90dvh; overflow-y: auto" align-center append-to-body :close-on-click-modal="false">
    <section class="workflow-intro">
      <p class="workflow-eyebrow">使用流程</p>
      <h2>从现场接入到事件闭环</h2>
      <p class="workflow-description">了解三个工作环节，开始查看现场与处理道路风险。</p>
      <div class="workflow-steps">
        <article v-for="(step, index) in steps" :key="step.title">
          <span class="workflow-number" :class="{ 'is-done': step.done }">{{ step.done ? '✓' : index + 1 }}</span>
          <div><h3>{{ step.title }}</h3><p>{{ step.text }}</p></div>
        </article>
      </div>
    </section>
    <template #footer><span class="workflow-hint">之后可通过顶部“使用流程”再次查看。</span><ElButton type="primary" @click="acknowledge">已知晓</ElButton></template>
  </ElDialog>
</template>
<style scoped>
.workflow-intro { color: #482b57; }
.workflow-eyebrow { margin: 0 0 8px; font-size: 13px; color: #87569c; letter-spacing: 2px; }
.workflow-intro h2 { margin: 0; font-size: 24px; line-height: 1.4; }
.workflow-description { margin: 10px 0 24px; color: #84738d; line-height: 1.7; }
.workflow-steps { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
.workflow-steps article { padding: 20px 16px; border: 1px solid #e8dbef; border-radius: 14px; background: linear-gradient(145deg, #faf6fc, #fff); }
.workflow-number { display: grid; place-items: center; width: 34px; height: 34px; margin-bottom: 16px; border-radius: 10px; color: #682785; background: #edddf3; font-weight: 600; }
.workflow-number.is-done { color: #246c58; background: #e0f0e9; }
.workflow-steps h3 { margin: 0 0 10px; font-size: 16px; }
.workflow-steps p { margin: 0; font-size: 14px; line-height: 1.8; color: #7c6887; }
.workflow-hint { display: inline-block; margin: 18px 16px 0 0; color: #8d7b97; font-size: 13px; }
@media (max-width: 620px) {
  .workflow-intro h2 { font-size: 21px; }
  .workflow-description { margin-bottom: 16px; }
  .workflow-steps { grid-template-columns: 1fr; gap: 12px; }
  .workflow-steps article { display: flex; gap: 14px; padding: 16px; }
  .workflow-number { flex-shrink: 0; margin: 0; }
  .workflow-hint { display: block; margin: 10px 0 14px; }
}
</style>
