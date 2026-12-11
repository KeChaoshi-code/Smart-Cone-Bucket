<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage, ElOption, ElPagination, ElSelect, ElTable, ElTableColumn, ElTag } from 'element-plus'
import { allPages, api } from '../services/api'
import { accountCreateBody, accountTypeLabels, accountValidation, PASSWORD_MIN_LENGTH } from '../services/users'
import { formatTime, label } from '../services/labels'
import { routeQuery } from '../router'
import UiIcon from '../components/UiIcon.vue'
import type { AccountType, Role, User } from '../types'
interface ManagedUser extends User { enabled: boolean; created_at: string }
const users = ref<ManagedUser[]>([]), loading = ref(false), busy = ref(false), open = ref(false), error = ref(''), formError = ref(''), search = ref(''), role = ref(''), purpose = ref(''), page = ref(1)
const form = reactive({ username: '', password: '', confirm_password: '', role: 'viewer' as Role, account_type: 'app' as 'app' | 'web' })
const filtered = computed(() => users.value.filter(user => (!purpose.value || (user.account_type || 'both') === purpose.value) && (!role.value || user.role === role.value) && user.username.toLowerCase().includes(search.value.toLowerCase())))
const rows = computed(() => filtered.value.slice((page.value - 1) * 10, page.value * 10))
let request: AbortController | undefined; let active = true
async function load() {
  request?.abort(); const controller = new AbortController(); request = controller; loading.value = true; error.value = ''
  try { const value = await allPages<ManagedUser>('/api/v1/users', controller.signal); if (active && !controller.signal.aborted) users.value = value }
  catch (exception) { if (active && !controller.signal.aborted) error.value = exception instanceof Error ? exception.message : '用户列表读取失败' }
  finally { if (request === controller) loading.value = false }
}
function clearPasswords() { form.password = ''; form.confirm_password = '' }
function beginCreate(type: 'app' | 'web') {
  if (busy.value) return
  clearPasswords(); form.username = ''; form.account_type = type; form.role = type === 'app' ? 'viewer' : 'operator'; formError.value = ''; open.value = true
}
async function create() {
  if (busy.value || !active) return
  formError.value = accountValidation(form.username, form.password, form.confirm_password)
  if (formError.value) return
  busy.value = true
  try {
    await api('/api/v1/users', { method: 'POST', body: JSON.stringify(accountCreateBody(form)) })
    if (active) { open.value = false; ElMessage.success(`${accountTypeLabels[form.account_type]}已创建`); await load() }
  } catch (exception) { if (active) formError.value = exception instanceof Error ? exception.message : '用户创建失败' }
  finally { clearPasswords(); busy.value = false }
}
watch(open, value => { if (!value) clearPasswords(); else formError.value = '' })
watch(purpose, () => { role.value = ''; page.value = 1 })
watch(() => filtered.value.length, length => { page.value = Math.min(page.value, Math.max(1, Math.ceil(length / 10))) })
watch(routeQuery, query => { const type = query.get('create'); if (type === 'app' || type === 'web') beginCreate(type) }, { immediate: true })
onMounted(load)
onUnmounted(() => { active = false; request?.abort(); clearPasswords() })
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">账号与权限</p><h1>用户管理</h1><p class="muted">按使用端创建账号：App 用户通过设备绑定开展现场操作，云平台用户按角色管理业务。</p></div><div class="center-action-buttons"><ElButton @click="beginCreate('web')">创建云平台用户</ElButton><ElButton type="primary" @click="beginCreate('app')"><UiIcon name="users" :size="19" />创建 App 用户</ElButton></div></section>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" show-icon />
  <section class="panel"><div class="table-tools"><ElInput v-model="search" placeholder="搜索用户名" clearable @input="page = 1" /><ElSelect v-model="purpose" placeholder="全部账号用途" clearable @change="page = 1"><ElOption v-for="kind in (['app','web','both'] as AccountType[])" :key="kind" :value="kind" :label="accountTypeLabels[kind]" /></ElSelect><ElSelect v-if="purpose !== 'app'" v-model="role" placeholder="全部平台角色" clearable @change="page = 1"><ElOption v-for="kind in ['admin','operator','viewer']" :key="kind" :value="kind" :label="label(kind)" /></ElSelect><span class="muted">共 {{ filtered.length }} 个账号</span><ElButton :loading="loading" @click="load">刷新列表</ElButton></div>
    <ElTable :data="rows" :empty-text="loading ? '正在读取账号…' : '暂无匹配账号'"><ElTableColumn prop="username" label="用户名" min-width="150" /><ElTableColumn label="账号用途" min-width="170"><template #default="{row}"><ElTag :type="row.account_type === 'app' ? 'success' : row.account_type === 'web' ? 'primary' : 'info'">{{ accountTypeLabels[(row.account_type || 'both') as AccountType] }}</ElTag></template></ElTableColumn><ElTableColumn label="权限" min-width="160"><template #default="{row}">{{ row.account_type === 'app' ? '仅操作本人绑定设备' : label(row.role) }}</template></ElTableColumn><ElTableColumn label="接入状态" min-width="100"><template #default="{row}">{{ row.enabled ? '已启用' : '已停用' }}</template></ElTableColumn><ElTableColumn label="创建时间" min-width="190"><template #default="{row}">{{ formatTime(row.created_at) }}</template></ElTableColumn></ElTable>
    <ElPagination v-model:current-page="page" :total="filtered.length" :page-size="10" layout="total, prev, pager, next" />
  </section>
  <section class="role-guide"><article><UiIcon name="devices" /><div><h3>App 用户</h3><p>从 App 登录，绑定主设备后查看状态、执行授权控制并上传记录。不能登录云平台工作台。</p></div></article><article><UiIcon name="shield" /><div><h3>云平台用户</h3><p>从 Web 登录，按管理员、操作员或只读角色访问。设备归属请分配给 App 用户。</p></div></article><article><UiIcon name="history" /><div><h3>兼容账号</h3><p>已有账号保留原有双端使用方式与绑定关系；新建账号请明确选择用途。</p></div></article></section>
  <ElDialog v-model="open" :title="`创建${accountTypeLabels[form.account_type]}`" width="min(94vw, 540px)" :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy" destroy-on-close @closed="clearPasswords"><ElAlert v-if="formError" :title="formError" type="error" :closable="false" /><ElForm label-position="top" :disabled="busy" @submit.prevent="create"><ElFormItem label="用户名"><ElInput v-model="form.username" maxlength="64" autocomplete="off" placeholder="支持中文、字母、数字及常用连接符" /></ElFormItem><ElFormItem label="账号用途"><span>{{ accountTypeLabels[form.account_type] }}</span></ElFormItem><ElFormItem v-if="form.account_type === 'web'" label="平台角色"><ElSelect v-model="form.role"><ElOption v-for="kind in ['viewer','operator','admin']" :key="kind" :value="kind" :label="label(kind)" /></ElSelect></ElFormItem><ElFormItem label="密码"><ElInput v-model="form.password" type="password" show-password autocomplete="new-password" maxlength="1024" :placeholder="`至少 ${PASSWORD_MIN_LENGTH} 个字符`" /></ElFormItem><ElFormItem label="确认密码"><ElInput v-model="form.confirm_password" type="password" show-password autocomplete="new-password" maxlength="1024" placeholder="请再次输入密码" /></ElFormItem><p class="muted">{{ form.account_type === 'app' ? '创建后在 App 登录，再通过设备编号和绑定码建立归属；不开放全局管理权限。' : '创建后从 Web 登录；操作范围由平台角色决定，不用于 App 设备绑定。' }}</p><ElButton native-type="submit" type="primary" :loading="busy">创建账号</ElButton></ElForm></ElDialog>
</template>
