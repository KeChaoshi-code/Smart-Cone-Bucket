<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ElAlert, ElButton, ElForm, ElFormItem, ElInput } from 'element-plus'
import UiIcon from '../components/UiIcon.vue'
import { api, ApiError } from '../services/api'
import { setSession } from '../services/auth'
import { accountValidation, PASSWORD_MIN_LENGTH } from '../services/users'
import type { SetupStatus } from '../services/users'
import type { User } from '../types'
const username = ref(''); const password = ref(''); const confirmation = ref(''); const busy = ref(false); const error = ref('')
const setup = ref<SetupStatus>(); const checking = ref(true); const notice = ref('')
const initializing = computed(() => !!setup.value?.initialization_required)
const title = computed(() => initializing.value ? '创建首位管理员' : '登录管理平台')
let active = true; let controller: AbortController | undefined
async function loadSetup() {
  controller?.abort(); controller = new AbortController(); checking.value = true; error.value = ''
  try { const status = await api<SetupStatus>('/api/v1/auth/setup', { signal: controller.signal }); if (active) setup.value = status }
  catch (e) { if (active && !controller.signal.aborted) error.value = e instanceof Error ? e.message : '系统配置状态读取失败' }
  finally { if (active) checking.value = false }
}
async function submit() {
  if (busy.value || checking.value || !setup.value) return
  error.value = ''; notice.value = ''
  if (initializing.value) {
    error.value = accountValidation(username.value,password.value,confirmation.value)
    if (error.value) return
    if (!setup.value.setup_available || !setup.value.csrf_token) { error.value = '请通过本机地址或 SSH 端口转发完成首次配置'; return }
  } else if (!username.value.trim() || !password.value) { error.value = '请输入用户名和密码'; return }
  busy.value = true
  const credential = { username: username.value.trim(), password: password.value }
  try {
    if (initializing.value) {
      await api('/api/v1/auth/setup', { method: 'POST', headers: { 'X-Setup-CSRF': setup.value.csrf_token! }, body: JSON.stringify({ ...credential, confirm_password: confirmation.value }) })
      if (!active) return
      setup.value = { initialization_required: false, setup_available: false, password_min_length: PASSWORD_MIN_LENGTH }
      notice.value = '管理员已创建，正在进入工作台'
    }
    const result = await api<{ access_token: string; expires_in: number; user: User }>('/api/v1/auth/login', { method: 'POST', body: JSON.stringify(credential) })
    if (active) setSession(result.access_token,result.expires_in,result.user)
  } catch (e) {
    if (!active) return
    const message = e instanceof Error ? e.message : '请求失败，请重试'
    if (initializing.value && e instanceof ApiError && (e.status === 403 || e.status === 409)) { await loadSetup(); error.value = message }
    else error.value = notice.value ? '管理员已创建，请使用刚设置的账号密码登录' : message
  } finally { password.value = ''; confirmation.value = ''; busy.value = false }
}
onMounted(loadSetup)
onUnmounted(() => { active = false; controller?.abort(); password.value = ''; confirmation.value = '' })
</script>
<template>
  <main class="login-screen">
    <header class="login-brand"><span class="brand-symbol"><UiIcon name="shield" :size="30" /></span><strong>智警领航</strong><span>道路风险管理平台</span></header>
    <div class="login-center"><div class="login-welcome"><p>感知现场 · 守护通途</p><h1>每一处风险，都在视野之中</h1></div>
    <section class="login-panel"><div class="login-form"><span class="login-badge"><UiIcon name="shield" :size="18" />安全访问</span><h2>{{ title }}</h2><p class="muted">{{ initializing ? '设置你的管理员账号，完成后即可进入工作台。' : '使用已创建的账号查看设备、事件和任务。' }}</p>
      <ElAlert v-if="setup?.initialization_required && !setup.setup_available" title="请通过本机地址或 SSH 端口转发完成首次配置" type="warning" :closable="false" />
      <ElAlert v-if="error" :title="error" type="error" :closable="false" show-icon />
      <ElForm label-position="top" @submit.prevent="submit">
        <ElFormItem label="用户名"><ElInput v-model="username" autocomplete="username" maxlength="64" size="large" placeholder="请输入用户名" :disabled="busy || checking" /></ElFormItem>
        <ElFormItem label="密码"><ElInput v-model="password" type="password" show-password :autocomplete="initializing ? 'new-password' : 'current-password'" maxlength="1024" size="large" :placeholder="initializing ? `至少 ${PASSWORD_MIN_LENGTH} 个字符` : '请输入密码'" :disabled="busy || checking" /></ElFormItem>
        <ElFormItem v-if="initializing" label="确认密码"><ElInput v-model="confirmation" type="password" show-password autocomplete="new-password" maxlength="1024" size="large" placeholder="请再次输入密码" :disabled="busy" /></ElFormItem>
        <ElButton type="primary" native-type="submit" size="large" :loading="busy || checking" :disabled="!setup || (initializing && !setup.setup_available)" class="login-submit">{{ initializing ? '创建管理员并进入' : '登录工作台' }}<UiIcon name="arrow" :size="19" /></ElButton>
      </ElForm>
      <ElButton v-if="!setup || error" link :disabled="busy || checking" @click="loadSetup">重新检查连接</ElButton>
      <p class="login-note">{{ initializing ? '首次配置仅在尚无账号时开放，密码至少 5 个字符。' : '需要新账号？请联系管理员在用户管理中创建。' }}</p>
    </div></section>
    <div class="login-capabilities"><span><UiIcon name="map" :size="18" />实时风险地图</span><span><UiIcon name="devices" :size="18" />设备协同管理</span><span><UiIcon name="shield" :size="18" />事件全程追踪</span></div></div>
    <footer class="login-copyright">智警领航 · 智能移动式道路警示设施与云端事件管理系统</footer>
  </main>
</template>
