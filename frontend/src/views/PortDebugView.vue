<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ElAlert, ElButton, ElDialog, ElTable, ElTableColumn } from 'element-plus'
import { api } from '../services/api'
import { formatTime } from '../services/labels'
import { clientLabel, formatPreview, mergeMessages } from '../services/port-debug'
import type { DebugBatch, DebugMessage, DebugProtocol, DebugState } from '../services/port-debug'
import { routeQuery } from '../router'
defineProps<{ embedded?: boolean }>()

const state = ref<DebugState>()
const protocol = ref<DebugProtocol>('http')
const port = ref(8083)
const source = ref<'business' | 'receiver'>('business')
const observedPort = ref('8082')
const host = ref<'0.0.0.0' | '127.0.0.1'>('0.0.0.0')
const rows = ref<DebugMessage[]>([])
const selected = ref<DebugMessage>()
const detailOpen = ref(false)
const clientFilter = ref('')
const error = ref('')
const connectionError = ref('')
const filter = ref('')
const contextDevice = computed(() => routeQuery.value.get('device') || '')
const deviceOnly = ref(false)
// Shared navigation carries the device context, but account-level App requests
// (login, profile, device list) must remain visible unless filtering is explicit.
watch(routeQuery, query => { deviceOnly.value = !!query.get('device') && query.get('scope') === 'device' }, { immediate: true })
const paused = ref(false)
const busy = ref(false)
const missed = ref(0)
let alive = true
let cursor = 0
let bufferId = ''
let timer: ReturnType<typeof setTimeout> | undefined
let request: AbortController | undefined
let initialized = false
const portRows = computed(() => rows.value.filter(row => source.value !== 'business' || !observedPort.value || row.port === Number(observedPort.value)))
const hasFilters = computed(() => !!(filter.value.trim() || clientFilter.value || deviceOnly.value))
const visible = computed(() => portRows.value.filter(row => (!deviceOnly.value || row.device_code === contextDevice.value || row.target_device_code === contextDevice.value) && (!clientFilter.value || (row.client_kind ?? 'unknown') === clientFilter.value) && (!filter.value.trim() || JSON.stringify(row).toLocaleLowerCase().includes(filter.value.trim().toLocaleLowerCase()))).slice().reverse())
function clearFilters() { filter.value = ''; clientFilter.value = ''; deviceOnly.value = false }
function openDetail(row: DebugMessage) {
  // Keep the inspected message independent of polling, eviction and buffer resets.
  selected.value = JSON.parse(JSON.stringify(row)) as DebugMessage
  detailOpen.value = true
}
const address = computed(() => `${protocol.value === 'http' ? 'http' : protocol.value}://${host.value === '0.0.0.0' ? '<服务器 IP>' : '127.0.0.1'}:${port.value}${protocol.value === 'http' ? '/messages' : ''}`)
const example = computed(() => protocol.value === 'http'
  ? `curl -X POST http://127.0.0.1:${port.value}/messages -H 'Content-Type: application/json' -d '{"source":"app","device_code":"TEST-001","message":"hello"}'`
  : protocol.value === 'tcp' ? `printf '{"source":"device","message":"hello"}\\n' | nc 127.0.0.1 ${port.value}`
  : `printf '{"source":"device","message":"hello"}' | nc -u -w 1 127.0.0.1 ${port.value}`)

function schedule() {
  if (alive) timer = setTimeout(() => void load(), 1000)
}
async function load() {
  if (!alive || busy.value) return
  clearTimeout(timer)
  const controller = new AbortController()
  request = controller
  try {
    if (paused.value) {
      state.value = await api<DebugState>(`/api/v1/port-debug?source=${source.value}`, { signal: controller.signal })
    } else {
      const batch = await api<DebugBatch>(`/api/v1/port-debug/messages?after=${cursor}&limit=500&buffer_id=${bufferId}&source=${source.value}`, { signal: controller.signal })
      if (!alive || controller.signal.aborted) return
      // A backend restart resets in-memory sequence numbers and messages.
      if (bufferId && batch.state.buffer_id !== bufferId) { rows.value = []; missed.value = 0 }
      rows.value = mergeMessages(rows.value, batch.messages, batch.state.capacity)
      cursor = batch.cursor
      bufferId = batch.state.buffer_id
      missed.value += batch.missed
      state.value = batch.state
    }
    if (!alive || controller.signal.aborted) return
    if (state.value && (!initialized || state.value.running)) {
      protocol.value = state.value.protocol; host.value = state.value.host; port.value = state.value.port; initialized = true
    }
    connectionError.value = ''
  } catch (exception) {
    if (alive && !controller.signal.aborted) connectionError.value = exception instanceof Error ? exception.message : '读取消息失败'
  } finally {
    if (request === controller) { request = undefined; schedule() }
  }
}
async function control(action: 'start' | 'stop' | 'clear') {
  if (busy.value || !alive) return
  if (action === 'start' && (!Number.isInteger(port.value) || port.value < 1024 || port.value > 65535)) { error.value = '端口必须是 1024–65535 的整数'; return }
  busy.value = true
  clearTimeout(timer)
  request?.abort()
  const controller = new AbortController()
  request = controller
  try {
    if (action === 'clear') {
      await api(`/api/v1/port-debug/messages?source=${source.value}`, { method: 'DELETE', signal: controller.signal })
      if (!alive) return
      rows.value = []; missed.value = 0
    } else {
      const value = await api<DebugState>(`/api/v1/port-debug/${action}`, {
        method: 'POST', signal: controller.signal,
        ...(action === 'start' ? { body: JSON.stringify({ protocol: protocol.value, host: host.value, port: port.value }) } : {}),
      })
      if (!alive) return
      state.value = value
    }
    error.value = ''
  } catch (exception) {
    if (alive && !controller.signal.aborted) error.value = exception instanceof Error ? exception.message : '操作失败'
  } finally {
    if (request === controller) request = undefined
    busy.value = false
    if (alive) void load()
  }
}
void load()
function changeSource() {
  request?.abort(); request = undefined; clearTimeout(timer)
  rows.value = []; selected.value = undefined; detailOpen.value = false; clearFilters(); cursor = 0; bufferId = ''; missed.value = 0; initialized = false
  state.value = undefined; error.value = ''; connectionError.value = ''
  void load()
}
onUnmounted(() => { alive = false; clearTimeout(timer); request?.abort() })
</script>
<template>
  <section v-if="!embedded" class="page-heading"><div><p class="eyebrow">管理员专属 · 开发调试</p><h1>端口调试</h1><p class="muted">查看 App → 云端 → 设备的业务请求、响应、指令和回执。</p></div></section>
  <section class="panel debug-config"><label>查看链路 <select v-model="source" aria-label="调试数据来源" :disabled="busy" @change="changeSource"><option value="business">真实业务链路（HTTP / UDP）</option><option value="receiver">独立原始消息接收器</option></select></label><p v-if="source === 'business'">业务接入口：<strong>{{ state?.running ? '正在运行' : '等待业务接入口' }}</strong> · HTTP {{ state?.port ?? 8082 }}。设备上传UDP视频默认8083，App接收UDP视频与业务HTTP同号（默认8082），可选择对应端口查看订阅及完整帧摘要。业务服务随后端启动，无需点击监听；按设备编号或指令 ID 筛选，可核对下发与回执。</p><label v-if="source === 'business'">目标端口 <select v-model="observedPort" aria-label="筛选业务端口"><option value="8082">8082 · 业务HTTP / App视频UDP</option><option value="8083">8083 · 设备视频 UDP</option><option value="8000">8000 · Web 后端</option><option value="">全部业务端口</option></select></label></section>
  <ElAlert v-if="error || connectionError" :title="error || connectionError" type="error" :closable="false" />
  <section v-if="source === 'receiver'" class="panel debug-config">
    <form class="map-toolbar" @submit.prevent="control('start')">
      <label>协议 <select v-model="protocol" :disabled="busy || state?.running" aria-label="调试协议"><option value="http">HTTP</option><option value="tcp">TCP</option><option value="udp">UDP</option></select></label>
      <label>监听地址 <select v-model="host" :disabled="busy || state?.running" aria-label="监听地址"><option value="0.0.0.0">所有网卡（设备可访问）</option><option value="127.0.0.1">仅服务器本机</option></select></label>
      <label>端口 <input v-model.number="port" type="number" min="1024" max="65535" required :disabled="busy || state?.running" aria-label="调试端口"></label>
      <ElButton native-type="submit" type="primary" :loading="busy" :disabled="!state || state.running">开始监听</ElButton>
      <ElButton :disabled="busy || !state?.running" @click="control('stop')">停止监听</ElButton>
    </form>
    <p><strong :class="{ 'debug-active': state?.running }">{{ state?.running ? '正在监听' : '未监听' }}</strong> · <code>{{ address }}</code></p>
    <p class="muted">设备请使用服务器实际 IP，并放行所选协议的端口。SSH 转发只影响本机访问地址；Web 入口仍为 8080。</p>
    <p class="muted">此端口仅接收调试消息，不执行业务操作。HTTP 返回调试确认；TCP 按字节流分块显示且不应答；UDP 每个数据报一条。</p>
    <details><summary>服务器本机发送示例</summary><pre class="debug-content">{{ example }}</pre></details>
  </section>
  <section class="panel debug-messages">
    <div class="map-toolbar"><label>消息来源 <select v-model="clientFilter" aria-label="筛选消息来源"><option value="">全部来源</option><option value="device">设备</option><option value="app">App</option><option value="web">Web</option><option value="unknown">未知来源</option></select></label><input v-model="filter" maxlength="100" placeholder="筛选设备编号、App 账号、会话或消息内容" aria-label="筛选调试消息"><ElButton v-if="hasFilters" @click="clearFilters">清除筛选</ElButton><ElButton @click="paused = !paused">{{ paused ? '继续刷新' : '暂停刷新' }}</ElButton><ElButton :disabled="busy" @click="control('clear')">清空消息</ElButton><span class="muted">当前端口 {{ portRows.length }} 条 · 显示 {{ visible.length }} 条 · 服务端保留 {{ state?.retained ?? 0 }} / {{ state?.capacity ?? 500 }} 条</span></div>
    <div v-if="source === 'business' && contextDevice" class="debug-scope"><span class="muted">设备上下文：{{ contextDevice }}</span><label><input v-model="deviceOnly" type="checkbox" aria-label="仅显示当前设备消息">仅看此设备</label><span v-if="deviceOnly" class="muted">登录、设备列表等不含设备编号的请求将被隐藏。</span><span v-else class="muted">当前显示全部设备及 App 账号请求。</span></div>
    <p v-if="hasFilters" class="muted">当前筛选：{{ deviceOnly ? `设备 ${contextDevice}；` : '' }}{{ clientFilter ? `来源 ${clientFilter}；` : '' }}{{ filter.trim() ? `关键词「${filter.trim()}」` : '' }}</p>
    <ElAlert v-if="portRows.length && !visible.length" :title="`当前端口已有 ${portRows.length} 条消息，但均被筛选条件隐藏；点击‘清除筛选’可查看。`" type="warning" :closable="false" />
    <ElAlert v-if="paused" title="已暂停刷新；服务端继续接收，缓冲区满后会覆盖较早消息。" type="info" :closable="false" />
    <ElAlert v-if="missed" :title="`有 ${missed} 条消息未能读取，已超过接收缓冲或单次读取范围。`" type="warning" :closable="false" />
    <ElTable :data="visible" :empty-text="source === 'business' ? '暂无符合筛选条件的消息，等待 App 或设备请求业务接口' : '暂无消息，请启动接收器并向该端口发送数据'" @row-click="openDetail">
      <ElTableColumn label="接收时间" min-width="175"><template #default="{ row }">{{ formatTime(row.received_at) }}</template></ElTableColumn>
      <ElTableColumn label="发送方 / 关联设备" min-width="230"><template #default="{ row }"><strong>{{ clientLabel(row as DebugMessage) }}</strong><span v-if="row.username"> · {{ row.username }}（用户 #{{ row.user_id }}）</span><span v-else-if="row.claimed_username"> · {{ row.claimed_username }}（待验证）</span><small v-if="row.device_code" class="debug-size">{{ row.client_kind === 'device' ? '上报设备' : '关联设备' }}：{{ row.device_code }}</small><small v-if="row.target_device_code" class="debug-size">实际执行设备：{{ row.target_device_code }}</small><small v-if="row.app_session_ref" class="debug-size">App 会话：{{ row.app_session_ref }}</small><small class="debug-size">{{ row.source }}</small></template></ElTableColumn>
      <ElTableColumn label="协议 / 端口" width="130"><template #default="{ row }">{{ row.protocol.toUpperCase() }} / {{ row.port }}</template></ElTableColumn>
      <ElTableColumn label="请求 / 大小" min-width="140"><template #default="{ row }">{{ row.method || '' }} {{ row.path || '' }}<small class="debug-size">{{ row.size }} B {{ row.status ? `· HTTP ${row.status}` : '' }}</small></template></ElTableColumn>
      <ElTableColumn label="内容预览（点击查看）" min-width="260"><template #default="{ row }"><span class="debug-preview">{{ row.content?.slice(0, 160) || '（空消息体，点击查看参数和响应）' }}</span></template></ElTableColumn>
      <ElTableColumn label="操作" width="105" fixed="right"><template #default="{ row }"><ElButton link type="primary" @click.stop="openDetail(row as DebugMessage)">查看详情</ElButton></template></ElTableColumn>
    </ElTable>
    <ElDialog v-model="detailOpen" title="消息链路详情" width="min(1100px, 94vw)" append-to-body>
      <div v-if="selected" class="debug-detail">
        <h3>{{ clientLabel(selected) }} · 消息 #{{ selected.id }} · {{ selected.status ? `HTTP ${selected.status}` : selected.protocol.toUpperCase() }}</h3>
        <dl class="debug-metadata">
          <dt>接收时间</dt><dd>{{ formatTime(selected.received_at) }}</dd>
          <dt>来源地址</dt><dd>{{ selected.source }} → 服务器 {{ selected.port }}</dd>
          <template v-if="selected.username"><dt>已验证账号</dt><dd>{{ selected.username }}（用户 #{{ selected.user_id }}）</dd></template>
          <template v-else-if="selected.claimed_username"><dt>请求中的账号</dt><dd>{{ selected.claimed_username }}（身份未验证）</dd></template>
          <template v-if="selected.app_session_ref"><dt>App 会话</dt><dd>{{ selected.app_session_ref }}（登录会话标识）</dd></template>
          <template v-if="selected.device_code"><dt>{{ selected.client_kind === 'device' ? '上报设备' : '关联设备' }}</dt><dd>{{ selected.device_code }} {{ selected.device_type || '' }}</dd></template>
          <template v-if="selected.command_id"><dt>指令 ID</dt><dd>{{ selected.command_id }}</dd></template>
          <template v-if="selected.target_device_code"><dt>实际执行设备</dt><dd>{{ selected.target_device_code }}</dd></template>
          <template v-if="selected.deployment_id"><dt>布设任务</dt><dd>{{ selected.deployment_id }}</dd></template>
          <template v-if="selected.image_id"><dt>图片 ID</dt><dd>{{ selected.image_id }}</dd></template>
          <dt>请求</dt><dd>{{ selected.protocol.toUpperCase() }} {{ selected.method }} {{ selected.path }}</dd>
          <template v-if="selected.trace_id"><dt>Trace ID</dt><dd>{{ selected.trace_id }} · {{ selected.duration_ms }} ms</dd></template>
        </dl>
        <p v-if="selected.note" class="muted">{{ selected.note }}</p>
        <template v-if="selected.query && Object.keys(selected.query).length"><h4>查询参数</h4><pre class="debug-content">{{ JSON.stringify(selected.query, null, 2) }}</pre></template>
        <div class="debug-payloads">
          <section><h4>请求内容 · {{ selected.size }} 字节</h4><p v-if="selected.truncated" class="muted">请求超过预览上限，以下为截取内容。</p><pre class="debug-content">{{ formatPreview(selected.content) }}</pre></section>
          <section v-if="selected.response_content !== undefined"><h4>云端响应 · HTTP {{ selected.status }} · {{ selected.response_size ?? 0 }} 字节</h4><p v-if="selected.response_truncated" class="muted">响应超过预览上限，以下为截取内容。</p><pre class="debug-content">{{ formatPreview(selected.response_content) }}</pre></section>
        </div>
        <p class="muted">此详情保留打开时的快照，自动刷新和消息清空不会打断查看。App 会话用于区分同一账号的不同登录实例。</p>
      </div>
    </ElDialog>
    <p class="muted">每秒刷新；各自保留最近 500 条内存调试消息，内容和响应各预览最多 8 KiB。清空或后端重启会丢失调试消息，业务记录仍保存在数据库中。binding_code 明文显示，密码、令牌等其他凭证脱敏，媒体正文仅显示元信息。</p>
  </section>
</template>
<style scoped>
.debug-config, .debug-messages { margin-bottom: 20px; }
.debug-config label { display: flex; align-items: center; gap: 8px; }
.debug-config input { width: 105px; }
.debug-scope, .debug-scope label { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.debug-scope { margin: 12px 0; }
.debug-active { color: #168350; }
.debug-content { background: #f6f5f8; border-radius: 8px; padding: 16px; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 420px; overflow: auto; user-select: text; }
.debug-preview { display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; white-space: pre-wrap; overflow-wrap: anywhere; cursor: pointer; }
.debug-size { display: block; color: #6b7280; }
.debug-metadata { display: grid; grid-template-columns: 100px minmax(0, 1fr); gap: 8px 12px; }
.debug-metadata dt { color: #6b7280; }
.debug-metadata dd { margin: 0; overflow-wrap: anywhere; }
.debug-payloads { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.debug-payloads section { min-width: 0; }
@media (max-width: 760px) { .debug-payloads { grid-template-columns: 1fr; } }
</style>
