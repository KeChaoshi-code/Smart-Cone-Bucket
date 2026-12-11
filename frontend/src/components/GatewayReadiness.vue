<script setup lang="ts">
import { onUnmounted, ref } from 'vue'
import { api } from '../services/api'
import { formatTime } from '../services/labels'
import { navigate } from '../router'
interface Overview {
  as_of:string; window_start:string
  devices:{enabled:number; contacted:number; online:number; bound:number}
  routes:{total:number; by_status:Record<string,number>}
  app_records:{task:number; snapshot:number; feedback:number}
  evidence_events:{total:number; by_status:Record<string,number>}
}
const summary = ref<Overview>(), error = ref(''), loading = ref(false)
const statuses:Record<string,string> = {queued:'待接收',accepted:'设备受理',completed:'设备完成',rejected:'设备拒绝 / 失败',stopped:'已停止',expired:'已过期',cancelled:'已取消'}
let request:AbortController | undefined, timer:ReturnType<typeof setTimeout> | undefined, alive = true
async function load() {
  clearTimeout(timer); request?.abort(); const controller = new AbortController(); request = controller
  loading.value = true
  try {
    const value = await api<Overview>('/api/v1/gateway/overview', {signal:controller.signal})
    if (alive && !controller.signal.aborted) {summary.value = value; error.value = ''}
  } catch (exception) { if (alive && !controller.signal.aborted) error.value = exception instanceof Error ? exception.message : '接入进展读取失败' }
  finally { if (alive && request === controller) {loading.value = false; timer = setTimeout(() => void load(), 30000)} }
}
void load()
onUnmounted(() => {alive = false; request?.abort(); clearTimeout(timer)})
</script>
<template>
  <section class="board-panel gateway-readiness"><header><h2>App与设备接入进展</h2><button :disabled="loading" @click="load">{{ loading ? '读取中…' : '刷新 ↻' }}</button></header>
    <p v-if="error" class="readiness-error" role="alert">{{ error }}；{{ summary ? '以下保留上次读取结果，可能已过期。' : '暂无可用统计。' }}</p>
    <template v-if="summary">
      <p class="muted">本次读取 {{ formatTime(summary.as_of) }} · 全平台</p>
      <div class="sidebar-metrics"><article><span>启用主控设备</span><strong>{{ summary.devices.enabled }}<small>台</small></strong></article><article><span>已有协议通信</span><strong>{{ summary.devices.contacted }}<small>台</small></strong></article><article><span>读取时8秒内通信</span><strong>{{ summary.devices.online }}<small>台</small></strong></article><article><span>已绑定用户</span><strong>{{ summary.devices.bound }}<small>台</small></strong></article></div>
      <p v-if="!summary.devices.contacted" class="muted">尚未记录设备通信。先核对设备编号、类型和服务器8082接入口。</p>
      <div class="readiness-links"><button @click="navigate('/devices')">登记设备 ↗</button><button @click="navigate('/device-bindings')">绑定交接 ↗</button><button @click="navigate('/gateway-console')">设备联调 ↗</button></div>
      <h3>近30天相对路线指令 {{ summary.routes.total }} 条</h3>
      <dl class="readiness-statuses"><template v-for="(name,status) in statuses" :key="status"><dt>{{ name }}</dt><dd>{{ summary.routes.by_status[status] || 0 }}</dd></template></dl>
      <p class="muted">仅统计deploy指令，每条按当前状态计数；设备受理后仍需等待完成回执。与三角牌任务、锥桶作业分别记录。</p>
      <p>App上报：任务 {{ summary.app_records.task }} · 图片 {{ summary.app_records.snapshot }} · 反馈 {{ summary.app_records.feedback }}</p>
      <p>关联图片事件 {{ summary.evidence_events.total }} 起 · 待核验 {{ summary.evidence_events.by_status.pending || 0 }} 起</p>
      <div class="readiness-links"><button @click="navigate('/gateway-console')">查看回执与上报 ↗</button><button @click="navigate('/events')">事件复核 ↗</button></div>
      <small class="muted">滚动30天创建记录，包含测试和演示。数据表示云端收到的通信、回执与上报；现场验收、持续稳定性和事故减少效果需另行实测。</small>
    </template><p v-else-if="loading" role="status">正在读取接入与处置证据…</p>
  </section>
</template>
<style scoped>
.gateway-readiness>p,.gateway-readiness>small,.gateway-readiness>h3,.readiness-links,.readiness-statuses {margin:12px 16px;}.gateway-readiness>small {display:block;line-height:1.6}.readiness-statuses {display:grid;grid-template-columns:1fr auto;gap:6px;}.readiness-statuses dd {margin:0;font-weight:600;}.readiness-links {display:flex;gap:12px;flex-wrap:wrap;}.readiness-links button {border:0;background:transparent;color:var(--el-color-primary);cursor:pointer;padding:0;}.readiness-error {color:var(--el-color-danger);}
</style>
