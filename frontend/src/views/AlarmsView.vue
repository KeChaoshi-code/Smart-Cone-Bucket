<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ElAlert, ElButton, ElMessageBox, ElPagination, ElTable, ElTableColumn, ElTag } from 'element-plus'
import { routeQuery } from '../router'
import { queryId } from '../services/navigation'
import { data, refresh } from '../services/data'
import { session } from '../services/auth'
import { api } from '../services/api'
import { alarmActions, alarmLabels, evidenceLabels } from '../services/history'
import { formatTime, label } from '../services/labels'
type Evidence = { active?: boolean | null; observed_at?: string; measured_value?: number | null; threshold?: number; expected_spacing_m?: number | null; unit?: string }
const search = ref(''); const status = ref(''); const kind = ref(''); const page = ref(1); const selectedId = ref<number>(); const busy = ref(false); const error = ref('')
let alive = true
onUnmounted(() => { alive = false })
const canWrite = computed(() => session.value?.user.role === 'admin' || session.value?.user.role === 'operator')
const filtered = computed(() => data.alarms.filter(row => (!status.value || row.status === status.value) && (!kind.value || row.alarm_type === kind.value) && `${row.alarm_code} ${row.title} ${data.devices.find(d => d.id === row.device_id)?.device_code}`.toLowerCase().includes(search.value.toLowerCase())))
const rows = computed(() => filtered.value.slice((page.value - 1) * 20, page.value * 20))
const selected = computed(() => data.alarms.find(row => row.id === selectedId.value))
const kinds = computed(() => [...new Set(data.alarms.map(row => row.alarm_type))])
const evidence = computed(() => Object.entries((selected.value?.details.evidence ?? {}) as Record<string, Evidence>).map(([source, value]) => ({ source, ...value })))
watch(() => filtered.value.length, length => { page.value = Math.min(page.value, Math.max(1, Math.ceil(length / 20))) })
watch(routeQuery,query=>{const id=queryId(query,'alarm_id');if(id){selectedId.value=id;status.value='';search.value='';page.value=1}},{immediate:true})
async function action(identifier: number, name: string) {
  const row = data.alarms.find(value => value.id === identifier)
  if (busy.value || !row || !alive) return
  busy.value = true
  let description: string
  try { description = (await ElMessageBox.prompt('填写处置说明。知悉不表示故障消失；恢复需要有效现场证据。', alarmLabels[name] || name, { confirmButtonText: '确认登记', cancelButtonText: '取消', inputValue: '', inputValidator: value => !value || value.length <= 1000 || '说明最多 1000 字符' })).value }
  catch { busy.value = false; return }
  if (!alive) { busy.value = false; return }
  busy.value = true; error.value = ''
  try { await api(`/api/v1/alarms/${row.id}/${name}`, { method: 'POST', body: JSON.stringify({ expected_revision: row.revision, description: description || null }) }); await refresh() }
  catch (exception) { error.value = exception instanceof Error ? exception.message : '告警处置失败'; await refresh() }
  finally { busy.value = false }
}
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">现场异常与恢复证据</p><h1>告警中心</h1><p class="muted">云端记录与展示异常；急停、避障和失联驻车由设备本地执行。</p></div><ElButton :loading="data.loading" @click="refresh">刷新告警</ElButton></section>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" />
  <section class="panel"><div class="map-toolbar"><input v-model="search" aria-label="搜索告警" placeholder="搜索编号、名称或设备" @input="page = 1"><select v-model="status" aria-label="告警状态" @change="page = 1"><option value="">全部状态</option><option v-for="value in ['open','acknowledged','resolved','closed']" :key="value" :value="value">{{ alarmLabels[value] }}</option></select><select v-model="kind" aria-label="告警类型" @change="page = 1"><option value="">全部类型</option><option v-for="value in kinds" :key="value" :value="value">{{ alarmLabels[value] || value }}</option></select></div>
    <ElTable :data="rows" empty-text="暂无匹配告警" @row-click="selectedId = $event.id"><ElTableColumn prop="title" label="告警" min-width="180" /><ElTableColumn label="设备" min-width="165"><template #default="{ row }">{{ data.devices.find(d => d.id === row.device_id)?.device_code || row.device_id }}</template></ElTableColumn><ElTableColumn label="等级" width="80"><template #default="{ row }">{{ label(row.severity) }}</template></ElTableColumn><ElTableColumn label="状态" min-width="120"><template #default="{ row }"><ElTag :type="['open','acknowledged'].includes(row.status) ? 'warning' : 'info'">{{ alarmLabels[row.status] }}</ElTag></template></ElTableColumn><ElTableColumn label="产生时间" min-width="170"><template #default="{ row }">{{ formatTime(row.created_at) }}</template></ElTableColumn><ElTableColumn label="操作" min-width="200"><template #default="{ row }"><ElButton link @click.stop="selectedId = row.id">详情</ElButton><ElButton v-for="name in canWrite ? alarmActions(row.status) : []" :key="name" link :disabled="busy" @click.stop="action(row.id, name)">{{ alarmLabels[name] }}</ElButton></template></ElTableColumn></ElTable>
    <ElPagination v-model:current-page="page" :page-size="20" :total="filtered.length" layout="total, prev, pager, next" />
  </section>
  <section v-if="selected" class="panel"><h2>{{ selected.title }} · {{ alarmLabels[selected.status] }}</h2><dl class="detail-list"><dt>告警编号</dt><dd>{{ selected.alarm_code }}</dd><dt>道路事件</dt><dd>{{ data.events.find(e => e.id === selected?.event_id)?.event_code || selected.event_id || '无关联' }}</dd><dt>作业 / 任务</dt><dd>{{ data.operations.find(o => o.id === selected?.cone_operation_id)?.operation_code || data.tasks.find(t => t.id === selected?.triangle_task_id)?.task_code || '无关联' }}</dd><dt>现场发现</dt><dd>{{ formatTime(selected.observed_at) }}</dd><dt>知悉 / 恢复 / 关闭</dt><dd>{{ formatTime(selected.acknowledged_at) }} / {{ formatTime(selected.resolved_at) }} / {{ formatTime(selected.closed_at) }}</dd><dt>说明</dt><dd>{{ selected.description || '暂无说明' }}</dd></dl>
    <h3>规则与采样证据</h3><ElTable :data="evidence" empty-text="暂无采样证据"><ElTableColumn label="来源" min-width="150"><template #default="{ row }">{{ evidenceLabels[row.source] || '现场证据' }}</template></ElTableColumn><ElTableColumn label="条件" width="100"><template #default="{ row }">{{ row.active === true ? '异常' : row.active === false ? '已恢复' : '未知' }}</template></ElTableColumn><ElTableColumn label="实测 / 阈值" min-width="180"><template #default="{ row }">{{ row.measured_value ?? '未测得' }} / {{ row.threshold ?? '不适用' }} {{ row.unit || '' }}<small v-if="row.expected_spacing_m != null" class="block muted">登记间距 {{ row.expected_spacing_m }} 米</small></template></ElTableColumn><ElTableColumn label="采样时间" min-width="170"><template #default="{ row }">{{ formatTime(row.observed_at) }}</template></ElTableColumn></ElTable>
  </section>
</template>
