<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { ElAlert, ElButton, ElForm, ElFormItem, ElInput, ElOption, ElSelect } from 'element-plus'
import { api } from '../services/api'
import { applyRealtime, refresh } from '../services/data'
import { label } from '../services/labels'
import type { Device, DeviceType } from '../types'

const props = defineProps<{ gateway?: boolean }>()
const emit = defineEmits<{ created: [device: Device]; saving: [value: boolean] }>()
const types = computed<DeviceType[]>(() => props.gateway ? ['master_cone', 'triangle'] : ['triangle', 'master_cone', 'slave_cone'])
const form = ref({ device_code: '', name: '', device_type: (props.gateway ? 'master_cone' : 'triangle') as DeviceType })
const saving = ref(false), error = ref('')
let mounted = true
onUnmounted(() => { mounted = false })

async function create() {
  if (saving.value || !mounted) return
  error.value = ''
  const body = { ...form.value, device_code: form.value.device_code.trim(), name: form.value.name.trim() }
  if (!body.device_code || !body.name) { error.value = '请填写设备编号和名称'; return }
  if (!types.value.includes(body.device_type)) { error.value = '请选择当前入口支持的设备类型'; return }
  saving.value = true; emit('saving', true)
  try {
    const device = await api<Device>('/api/v1/devices', { method: 'POST', body: JSON.stringify(body) })
    if (!mounted) return
    applyRealtime({ type: 'device_created', timestamp: device.created_at, data: { device } })
    void refresh()
    emit('created', device)
  } catch (exception) {
    if (mounted) error.value = exception instanceof Error ? exception.message : '设备登记失败，请重试'
  } finally {
    saving.value = false
    if (mounted) emit('saving', false)
  }
}
</script>
<template>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" />
  <ElForm label-position="top" :disabled="saving" @submit.prevent="create">
    <ElFormItem label="设备编号"><ElInput v-model="form.device_code" required maxlength="64" :placeholder="gateway ? '例如 CONE-M-002，须与固件一致' : '例如 Triangle-001，须与固件一致'" /></ElFormItem>
    <ElFormItem label="设备名称"><ElInput v-model="form.name" required maxlength="128" placeholder="填写便于辨认的名称" /></ElFormItem>
    <ElFormItem label="设备类型"><ElSelect v-model="form.device_type"><ElOption v-for="type in types" :key="type" :value="type" :label="label(type)" /></ElSelect></ElFormItem>
    <p v-if="gateway" class="muted">此处登记主锥桶或三角牌；从锥桶请在设备中心登记并通过作业编组管理。编号和类型须与固件一致。</p>
    <p v-else class="muted">编号和类型须与固件一致。8082设备在“联调中心 → 设备控制”设置App绑定码；原有设备上报接口在“编辑 / 凭证”签发独立凭证。</p>
    <p class="muted">登记后默认启用，实际通信状态以设备上报为准；登记不会自动连接或控制设备。</p>
    <ElButton type="primary" native-type="submit" :loading="saving">确认登记</ElButton>
  </ElForm>
</template>
