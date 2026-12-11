<script setup lang="ts">
import { onUnmounted, ref } from 'vue'
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage, ElMessageBox, ElSwitch } from 'element-plus'
import { api } from '../services/api'
import { refresh } from '../services/data'
import type { Device } from '../types'
const emit = defineEmits<{ done: [] }>()
const props = defineProps<{ device: Device }>()
const name = ref(props.device.name); const enabled = ref(props.device.enabled); const busy = ref(false); const error = ref(''); const token = ref(''); const credentialsOpen = ref(false)
const bindingCode = ref(''), bindingNotice = ref('')
let mounted = true
onUnmounted(() => { mounted = false; token.value = ''; bindingCode.value = '' })
async function saveBindingCode() {
  if (busy.value || !mounted || !bindingCode.value) return
  busy.value = true; error.value = ''; bindingNotice.value = ''
  try {
    await api(`/api/v1/gateway/devices/${encodeURIComponent(props.device.device_code)}/binding-code`, {
      method:'PUT', body:JSON.stringify({binding_code:bindingCode.value})})
    if (mounted) {bindingCode.value='';bindingNotice.value=`${props.device.device_code} 的绑定码已保存`}
  } catch(e) {if(mounted)error.value=e instanceof Error ? e.message : '绑定码保存失败'}
  finally {busy.value=false}
}
async function save() {
  if (busy.value || !mounted) return
  busy.value = true; error.value = ''
  const deviceId = props.device.id
  const change = { name: name.value, enabled: enabled.value }
  try {
    if (!change.enabled && props.device.enabled) {
      try { await ElMessageBox.confirm('停用设备会吊销其现有接入凭证。重新启用后需重新签发凭证。', '停用设备', { confirmButtonText: '停用', cancelButtonText: '取消', type: 'warning' }) } catch { return }
    }
    if (!mounted) return
    await api(`/api/v1/devices/${deviceId}`, { method: 'PATCH', body: JSON.stringify(change) })
    if (!mounted) return
    await refresh()
    if (mounted) { ElMessage.success('设备已更新'); emit('done') }
  }
  catch (e) { if (mounted) error.value = e instanceof Error ? e.message : '修改失败' }
  finally { busy.value = false }
}
async function credential(revoke: boolean) {
  if (busy.value || !mounted) return
  busy.value = true; error.value = ''
  const deviceId = props.device.id
  const title = revoke ? '吊销设备凭证' : '签发或轮换设备凭证'
  try {
    try { await ElMessageBox.confirm('现有凭证将立即失效。请确认该设备接入安排；此操作不会控制设备运动。', title, { confirmButtonText: '确认', cancelButtonText: '取消', type: 'warning' }) } catch { return }
    if (!mounted) return
    token.value = ''
    const value = await api<{device_token: string}>(`/api/v1/devices/${deviceId}/token`, { method: revoke ? 'DELETE' : 'POST' })
    if (!mounted) return
    if (revoke) ElMessage.success('凭证已吊销')
    else { token.value = value.device_token; credentialsOpen.value = true }
  } catch (e) { if (mounted) error.value = e instanceof Error ? e.message : '凭证操作失败' }
  finally { busy.value = false }
}
</script>
<template>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" />
  <ElForm label-position="top" :disabled="busy" @submit.prevent="save"><ElFormItem label="设备编号"><span>{{ device.device_code }}</span></ElFormItem><ElFormItem label="设备名称"><ElInput v-model="name" maxlength="128" /></ElFormItem><ElFormItem label="接入启用"><ElSwitch v-model="enabled" /></ElFormItem><ElButton type="primary" native-type="submit" :loading="busy">保存</ElButton></ElForm>
  <h3>App绑定码</h3><p class="muted">为当前这台设备配置。主桶、从桶分别设置，不共用推断值；新版App创建布设时会逐台校验。已有接力占用时请先结束任务。</p>
  <ElAlert v-if="bindingNotice" :title="bindingNotice" type="success" :closable="false" />
  <ElForm :disabled="busy" @submit.prevent="saveBindingCode"><ElFormItem label="设备绑定码"><ElInput v-model="bindingCode" type="password" show-password maxlength="128" autocomplete="new-password" aria-label="设备绑定码" /></ElFormItem><ElButton native-type="submit" :disabled="busy || !device.enabled || !bindingCode">保存绑定码</ElButton></ElForm>
  <h3>独立设备凭证</h3><p class="muted">凭证仅在签发时显示一次，不写入浏览器存储。Web 登录凭证不能用于设备接入。</p><ElButton :disabled="busy || !device.enabled" @click="credential(false)">签发 / 轮换</ElButton><ElButton type="danger" plain :disabled="busy" @click="credential(true)">吊销</ElButton>
  <ElDialog v-model="credentialsOpen" title="新设备凭证（仅显示一次）" append-to-body @close="token = ''"><p>请在关闭前复制到设备的安全配置中。关闭后不能再次读取。</p><ElInput :model-value="token" type="password" show-password readonly aria-label="新设备凭证" /><ElButton @click="credentialsOpen = false">已保存，关闭</ElButton></ElDialog>
</template>
