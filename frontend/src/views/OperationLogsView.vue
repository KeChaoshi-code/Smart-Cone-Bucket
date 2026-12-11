<script setup lang="ts">
import { onUnmounted, ref } from 'vue'
import { ElAlert, ElButton, ElTable, ElTableColumn } from 'element-plus'
import { api } from '../services/api'
import { formatTime } from '../services/labels'
import { historyLabels } from '../services/history'
import type { OperationLog } from '../types'
const rows = ref<OperationLog[]>([]); const error = ref(''); const loading = ref(false); const page = ref(0); const action = ref(''); const resource = ref(''); let request: AbortController | undefined
const actors: Record<string, string> = { web: '授权用户', device: '设备', system: '系统规则' }
const resources: Record<string, string> = { auth: '认证', user: '账号', device: '设备', event: '道路事件', triangle_task: '三角牌任务', cone_operation: '锥桶作业', alarm: '告警', device_binding: '设备绑定' }
async function load(next = page.value) {
  request?.abort(); const controller = new AbortController(); request = controller; loading.value = true; error.value = ''
  const params = new URLSearchParams({ limit: '50', offset: String(next * 50) })
  if (action.value.trim()) params.set('action', action.value.trim())
  if (resource.value) params.set('resource_type', resource.value)
  try { const values = await api<OperationLog[]>(`/api/v1/operation-logs?${params}`, { signal: controller.signal }); if (!controller.signal.aborted) { rows.value = values; page.value = next } }
  catch (exception) { if (!controller.signal.aborted) error.value = exception instanceof Error ? exception.message : '日志查询失败' }
  finally { if (request === controller) loading.value = false }
}
void load()
onUnmounted(() => request?.abort())
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">管理员专属</p><h1>日志</h1><p class="muted">查看身份、业务动作、资源和结果；高频轨迹采样在设备历史中查询。</p></div></section><ElAlert v-if="error" :title="error" type="error" :closable="false" />
  <section class="panel"><form class="map-toolbar" @submit.prevent="load(0)"><select v-model="resource" aria-label="日志资源"><option value="">全部业务</option><option v-for="(text, value) in resources" :key="value" :value="value">{{ text }}</option></select><input v-model="action" maxlength="64" aria-label="日志动作代码" placeholder="按动作代码精确查询（可选）"><ElButton native-type="submit" :loading="loading">查询</ElButton></form>
    <ElTable :data="rows" empty-text="暂无操作记录"><ElTableColumn label="时间" min-width="180"><template #default="{ row }">{{ formatTime(row.created_at) }}</template></ElTableColumn><ElTableColumn label="执行来源" min-width="140"><template #default="{ row }">{{ actors[row.actor_type] || row.actor_type }} {{ row.actor_id || '' }}</template></ElTableColumn><ElTableColumn label="动作" min-width="160"><template #default="{ row }">{{ historyLabels[row.action] || row.action }}</template></ElTableColumn><ElTableColumn label="业务资源" min-width="150"><template #default="{ row }">{{ resources[row.resource_type] || row.resource_type }} {{ row.resource_id || '' }}</template></ElTableColumn><ElTableColumn label="结果" width="90"><template #default="{ row }">{{ row.result === 'success' ? '成功' : row.result === 'rejected' ? '拒绝' : '失败' }}</template></ElTableColumn><ElTableColumn prop="description" label="说明" min-width="200" /></ElTable>
    <div class="map-toolbar"><ElButton :disabled="loading || page === 0" @click="load(page - 1)">上一页</ElButton><span>第 {{ page + 1 }} 页 · {{ rows.length }} 条</span><ElButton :disabled="loading || rows.length < 50" @click="load(page + 1)">下一页</ElButton></div>
  </section>
</template>
