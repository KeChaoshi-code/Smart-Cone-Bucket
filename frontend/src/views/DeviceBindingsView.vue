<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage, ElMessageBox, ElOption, ElPagination, ElSelect, ElTable, ElTableColumn, ElTag } from 'element-plus'
import UiIcon from '../components/UiIcon.vue'
import { bindingChange, canBind, loadBindingSnapshot, matchingDevices, removeBinding, replacedBindings, saveBinding } from '../services/device-bindings'
import type { BindingSnapshot, DeviceBinding } from '../services/device-bindings'
import type { Device } from '../types'
import { formatTime, label } from '../services/labels'
import { navigate } from '../router'
import { accountTypeLabels } from '../services/users'
defineProps<{ embedded?: boolean }>()

const snapshot = ref<BindingSnapshot>({ users: [], devices: [], bindings: [] })
const loading = ref(false), ready = ref(false), busy = ref(false), open = ref(false), error = ref(''), formError = ref('')
const search = ref(''), type = ref(''), state = ref(''), historyState = ref(''), tab = ref('devices'), page = ref(1)
const form = reactive({ user_id: undefined as number | undefined, device_id: undefined as number | undefined })
const matches = computed(() => matchingDevices(snapshot.value, search.value, type.value, state.value))
const history = computed(() => {
  const q = search.value.trim().toLocaleLowerCase()
  return snapshot.value.bindings.filter(row => (!historyState.value || row.binding_status === historyState.value) &&
    (!type.value || row.device.device_type === type.value) &&
    (!q || [row.user.username, row.device.device_code].some(text => text.toLocaleLowerCase().includes(q))))
})
const count = computed(() => tab.value === 'devices' ? matches.value.length : history.value.length)
const rows = computed(() => matches.value.slice((page.value - 1) * 10, page.value * 10))
const historyRows = computed(() => history.value.slice((page.value - 1) * 10, page.value * 10))
const eligible = computed(() => snapshot.value.devices.filter(canBind))
const users = computed(() => snapshot.value.users.filter(user => user.enabled && user.account_type !== 'web'))
const userById = computed(() => new Map(snapshot.value.users.map(user => [user.id, user])))
const bindings = computed(() => snapshot.value.bindings.filter(row => row.binding_status === 'active'))
const availableUsers = computed(() => users.value.filter(user => !bindings.value.some(row => row.user.id === user.id)).length)
const conflicts = computed(() => replacedBindings(snapshot.value.bindings, form.user_id ?? 0, form.device_id ?? 0))
const selectedUser = computed(() => users.value.find(user => user.id === form.user_id))
let request: AbortController | undefined, active = true
async function load() {
  request?.abort(); const controller = new AbortController(); request = controller
  loading.value = true; ready.value = false; error.value = ''
  try {
    const value = await loadBindingSnapshot(controller.signal)
    if (active && !controller.signal.aborted) { snapshot.value = value; ready.value = true }
  } catch (e) { if (active && !controller.signal.aborted) error.value = e instanceof Error ? e.message : '设备绑定读取失败' }
  finally { if (request === controller) loading.value = false }
}
function edit(device?: Device, binding?: DeviceBinding) {
  if (!ready.value || busy.value || loading.value) return
  form.device_id = device?.id
  form.user_id = binding && userById.value.get(binding.user.id)?.enabled ? binding.user.id : undefined
  formError.value = ''; open.value = true
}
async function save() {
  if (busy.value || !ready.value) return
  if (!form.user_id || !form.device_id) { formError.value = '请选择用户和设备'; return }
  const change = bindingChange(snapshot.value.bindings, form.user_id, form.device_id)
  busy.value = true; formError.value = ''
  try {
    if (conflicts.value.length) await ElMessageBox.confirm(
      `将解除 ${conflicts.value.map(row => `${row.user.username} ↔ ${row.device.device_code}`).join('、')}，并建立所选绑定。是否继续？`,
      '确认调整绑定', { type: 'warning', confirmButtonText: '确认调整', cancelButtonText: '取消' })
    if (!active) return
    await saveBinding(change)
    if (active) { open.value = false; ElMessage.success('绑定已保存，受影响的 App 连接将重新校验权限'); await load() }
  } catch (e) {
    if (e === 'cancel' || e === 'close' || !active) return
    // A timeout may follow a successful commit. Refresh before allowing another write.
    open.value = false; await load()
    if (active) error.value = `${e instanceof Error ? e.message : '绑定保存失败'}。请核对最新绑定关系后再操作。`
  } finally { busy.value = false }
}
async function unbind(binding: DeviceBinding) {
  if (busy.value || !ready.value) return
  busy.value = true
  try {
    await ElMessageBox.confirm(`解除 ${binding.user.username} 与 ${binding.device.device_code} 的绑定？历史记录将保留。`,
      '解除绑定', { type: 'warning', confirmButtonText: '解除绑定', cancelButtonText: '取消' })
    if (!active) return
    await removeBinding(binding.binding_id)
    if (active) { ElMessage.success('绑定已解除'); await load() }
  } catch (e) {
    if (e === 'cancel' || e === 'close' || !active) return
    await load(); if (active) error.value = `${e instanceof Error ? e.message : '解绑失败'}。请核对最新绑定关系。`
  } finally { busy.value = false }
}
watch([search, type, state, historyState, tab], () => { page.value = 1 })
watch(count, value => { page.value = Math.min(page.value, Math.max(1, Math.ceil(value / 10))) })
onMounted(load)
onUnmounted(() => { active = false; request?.abort() })
</script>
<template>
  <section class="page-heading" :class="{'center-actions':embedded}"><div v-if="!embedded"><p class="eyebrow">账号与现场设备</p><h1>设备绑定</h1><p class="muted">查看 App 用户与设备的匹配关系，统一管理绑定、调整与解绑。</p></div><div class="center-action-buttons"><ElButton @click="navigate('/users?create=app')">创建 App 用户</ElButton><ElButton type="primary" :disabled="!ready || busy || open" @click="edit()"><UiIcon name="users" :size="19" />设置绑定</ElButton></div></section>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" show-icon />
  <div class="binding-metrics"><article><span>可直接绑定设备</span><strong>{{ ready ? eligible.length : '—' }}<small> 台</small></strong></article><article><span>当前有效绑定</span><strong>{{ ready ? bindings.length : '—' }}<small> 组</small></strong></article><article><span>尚未绑定的启用账号</span><strong>{{ ready ? availableUsers : '—' }}<small> 个</small></strong></article></div>
  <section class="panel">
    <div class="binding-tabs" role="group" aria-label="绑定信息视图"><ElButton :type="tab === 'devices' ? 'primary' : 'default'" :aria-pressed="tab === 'devices'" @click="tab = 'devices'">设备匹配</ElButton><ElButton :type="tab === 'history' ? 'primary' : 'default'" :aria-pressed="tab === 'history'" @click="tab = 'history'">绑定历史</ElButton><ElButton :loading="loading" :disabled="busy || open" @click="load">刷新</ElButton></div>
    <div class="table-tools"><ElInput v-model="search" placeholder="搜索设备编号、用户名或设备名称" clearable /><ElSelect v-model="type" placeholder="全部设备类型" clearable><ElOption v-for="kind in ['triangle','master_cone','slave_cone']" :key="kind" :value="kind" :label="label(kind)" /></ElSelect><ElSelect v-if="tab === 'devices'" v-model="state" placeholder="全部绑定状态" clearable><ElOption value="bound" label="已绑定" /><ElOption value="unbound" label="未绑定" /></ElSelect><ElSelect v-else v-model="historyState" placeholder="全部历史状态" clearable><ElOption value="active" label="有效绑定" /><ElOption value="inactive" label="已解除" /></ElSelect><span class="muted">共 {{ count }} 条</span></div>
    <ElTable v-if="tab === 'devices'" :data="rows" row-key="device.id" :empty-text="loading ? '正在读取设备匹配…' : '暂无匹配设备'"><ElTableColumn label="设备" min-width="190"><template #default="{ row }"><strong>{{ row.device.device_code }}</strong><div class="muted">{{ row.device.name }}</div></template></ElTableColumn><ElTableColumn label="类型 / 状态" min-width="150"><template #default="{ row }">{{ label(row.device.device_type) }}<div class="muted">{{ row.device.enabled ? '已启用' : '已停用' }}</div></template></ElTableColumn><ElTableColumn label="匹配用户" min-width="160"><template #default="{ row }"><template v-if="row.binding"><strong>{{ row.binding.user.username }}</strong><div class="muted">{{ accountTypeLabels[userById.get(row.binding.user.id)?.account_type || 'both'] }} · {{ userById.get(row.binding.user.id)?.enabled ? '已启用' : '已停用' }}</div></template><span v-else class="muted">{{ row.device.device_type === 'slave_cone' ? '通过主锥桶编组管理' : '尚未绑定' }}</span></template></ElTableColumn><ElTableColumn label="绑定状态" min-width="110"><template #default="{ row }"><ElTag :type="row.binding ? 'success' : 'info'">{{ row.binding ? '已绑定' : '未绑定' }}</ElTag></template></ElTableColumn><ElTableColumn label="最近绑定时间" min-width="180"><template #default="{ row }">{{ row.binding ? formatTime(row.binding.created_at) : '—' }}</template></ElTableColumn><ElTableColumn label="操作" min-width="200"><template #default="{ row }"><ElButton v-if="canBind(row.device)" link type="primary" :disabled="!ready || busy || open" @click="edit(row.device, row.binding)">{{ row.binding ? '修改绑定' : '设置绑定' }}</ElButton><ElButton v-if="row.binding" link type="danger" :disabled="!ready || busy || open" @click="unbind(row.binding)">解除绑定</ElButton><span v-if="!canBind(row.device) && !row.binding" class="muted">{{ row.device.enabled ? '不支持直接绑定' : '停用设备' }}</span></template></ElTableColumn></ElTable>
    <ElTable v-else :data="historyRows" row-key="binding_id" empty-text="暂无绑定记录"><ElTableColumn prop="binding_id" label="记录编号" width="100" /><ElTableColumn prop="user.username" label="用户" min-width="150" /><ElTableColumn prop="device.device_code" label="设备" min-width="140" /><ElTableColumn label="状态" min-width="110"><template #default="{ row }"><ElTag :type="row.binding_status === 'active' ? 'success' : 'info'">{{ row.binding_status === 'active' ? '有效绑定' : '已解除' }}</ElTag></template></ElTableColumn><ElTableColumn label="建立时间" min-width="180"><template #default="{ row }">{{ formatTime(row.created_at) }}</template></ElTableColumn><ElTableColumn label="更新时间" min-width="180"><template #default="{ row }">{{ formatTime(row.updated_at) }}</template></ElTableColumn></ElTable>
    <ElPagination v-model:current-page="page" :total="count" :page-size="10" layout="total, prev, pager, next" />
  </section>
  <p class="muted binding-note">一个账号仅绑定一台三角牌或主锥桶，一台设备仅绑定一个账号。从锥桶通过主锥桶作业编组管理。绑定调整及解绑均保留历史，可在“日志”中查询。</p>
  <ElDialog v-model="open" title="设置 App 用户与设备绑定" width="min(94vw, 620px)" :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy" destroy-on-close>
    <ElAlert v-if="formError" :title="formError" type="error" :closable="false" />
    <ElForm label-position="top" @submit.prevent="save"><ElFormItem label="App 用户"><ElSelect v-model="form.user_id" filterable placeholder="搜索并选择已启用的账号" :disabled="busy"><ElOption v-for="user in users" :key="user.id" :value="user.id" :label="`${user.username} · ${accountTypeLabels[user.account_type || 'both']}`" /></ElSelect></ElFormItem><ElFormItem label="设备"><ElSelect v-model="form.device_id" filterable placeholder="搜索设备编号或名称" :disabled="busy"><ElOption v-for="device in eligible" :key="device.id" :value="device.id" :label="`${device.device_code} · ${device.name} · ${label(device.device_type)}`" /></ElSelect></ElFormItem>
      <div v-if="conflicts.length" class="binding-impact"><strong>本次调整将解除以下关系</strong><p v-for="item in conflicts" :key="item.binding_id">{{ item.user.username }} <span>↔</span> {{ item.device.device_code }}</p></div>
      <p class="muted">管理员可直接设置绑定，无需索取用户密码或设备绑定码。变更绑定将取消该设备8082接口的待执行指令、结束遥控并请求禁用控制。既有业务任务和历史仍关联原设备；请核对设备回执并完成现场交接。</p><p v-if="selectedUser?.role !== 'admin'" class="muted">App账号仅访问本人绑定设备；普通兼容账号首次绑定后也限定设备范围，解绑后不会恢复全局查看权限。</p><p v-if="selectedUser?.account_type === 'app'" class="muted">此账号仅供App登录，可操作本人绑定设备并上传记录。</p><p v-else-if="selectedUser?.role === 'viewer'" class="muted">此兼容账号在Web保持只读，使用App可操作本人绑定设备。</p>
      <div class="binding-dialog-actions"><ElButton :disabled="busy" @click="open = false">取消</ElButton><ElButton native-type="submit" type="primary" :loading="busy" :disabled="!form.user_id || !form.device_id">保存绑定</ElButton></div>
    </ElForm>
  </ElDialog>
</template>
