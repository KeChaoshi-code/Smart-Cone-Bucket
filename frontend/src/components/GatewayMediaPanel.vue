<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import UiIcon from './UiIcon.vue'
import type { GatewaySnapshot } from '../services/gateway'

const props = defineProps<{
  snapshot?: GatewaySnapshot; videoUrl: string; imageUrl: string; busy: boolean
  deviceSelected: boolean; expanded: boolean; stale: boolean
  startBlocked: string; captureBlocked: string; lightingBlocked: string
}>()
const emit = defineEmits<{
  action: [action: 'lighting-test' | 'video/start' | 'video/stop']
  capture: []; expand: []; interaction: []
}>()
const mode = ref<'live' | 'snapshot'>('live')
const stage = ref<HTMLElement>()
const fullscreen = ref(false)
const liveError = ref(false), stillError = ref(false)
const activeURL = computed(() => mode.value === 'live' ? props.videoUrl : props.imageUrl)
const failed = computed(() => mode.value === 'live' ? liveError.value : stillError.value)
const communicationDelay = computed(() => {
  const value = props.snapshot?.status?.http_rtt_ms
  return !props.stale && props.snapshot?.online && typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? Math.round(value) : null
})
const lighting = computed(() => props.snapshot?.status?.lighting)
const lightStates: Record<string, string> = {
  booting:'启动中', connecting:'连接中', offline:'设备失联', idle:'待机（控制未启用）', ready:'控制已启用',
  forward:'前进', backward:'后退', left:'左转', right:'右转', deploying:'路线执行中', deployed:'本阶段动作完成',
  paused:'路线已暂停', skipped:'已隔离', cancelled:'路线已取消', capturing:'正在拍照',
  local_locked:'本地锁定', fault:'设备故障', self_test:'灯带自检中',
}
const lightPatterns: Record<string, string> = {
  white_pulse:'白色呼吸', blue_blink:'蓝色闪烁', red_slow_blink:'红色慢闪', green_steady:'绿色常亮',
  cyan_steady:'青色常亮', yellow_blink:'黄色闪烁', yellow_double_blink:'黄色双闪',
  yellow_half_a_blink:'A侧黄色闪烁', yellow_half_b_blink:'B侧黄色闪烁', yellow_steady:'黄色常亮',
  cyan_blink:'青色闪烁', purple_slow_blink:'紫色慢闪', purple_steady:'紫色常亮', purple_blink:'紫色闪烁',
  red_steady:'红色常亮', red_fast_blink:'红色快闪', rgb_white_test:'彩色与白光自检', off:'已熄灭',
}
const lightTests: Record<string, string> = {
  none:'尚未自检', running:'自检中', completed:'自检完成', rejected:'自检被拒绝', interrupted:'自检已中断',
}
const lightingState = computed(() => props.stale ? '待同步'
  : lighting.value?.state ? lightStates[lighting.value.state] || '未知灯光状态' : '未上报')
const lightingPattern = computed(() => props.stale || !lighting.value?.pattern ? ''
  : lightPatterns[lighting.value.pattern] || '未识别灯效')
const lightingTest = computed(() => props.stale ? '等待状态同步'
  : lighting.value?.test_status ? lightTests[lighting.value.test_status] || '未知自检状态' : '尚未自检')
const receiving = computed(() => !props.stale && props.snapshot?.video?.enabled
  && props.snapshot.video.frames > 0 && props.snapshot.video.frame_age_ms != null
  && props.snapshot.video.frame_age_ms < (props.snapshot.video.transport === 'udp' ? 2000 : 10000))
watch(() => props.videoUrl, url => { liveError.value = false; if (url) mode.value = 'live' })
watch(() => props.imageUrl, (url, previous) => {
  stillError.value = false
  if (url && !previous && !props.videoUrl) mode.value = 'snapshot'
})
function selectMode(value: 'live' | 'snapshot') { emit('interaction'); mode.value = value }
async function toggleFullscreen() {
  emit('interaction')
  if (!stage.value) return
  try {
    if (document.fullscreenElement === stage.value) await document.exitFullscreen()
    else if (stage.value.requestFullscreen) await stage.value.requestFullscreen()
    else emit('expand')
  } catch { emit('expand') }
}
function fullscreenChanged() { fullscreen.value = document.fullscreenElement === stage.value }
onMounted(() => document.addEventListener('fullscreenchange', fullscreenChanged))
onUnmounted(() => {
  document.removeEventListener('fullscreenchange', fullscreenChanged)
  if (stage.value && document.fullscreenElement === stage.value) void document.exitFullscreen().catch(() => {})
})
</script>
<template>
  <section class="media-panel" aria-labelledby="media-heading">
    <header class="media-heading">
      <div class="media-title"><span class="media-icon"><UiIcon name="camera" :size="20" /></span><div><p>现场画面</p><h2 id="media-heading">视频与快照</h2></div></div>
      <button class="expand-button" type="button" :aria-pressed="expanded" @click="emit('interaction'); emit('expand')"><UiIcon :name="expanded ? 'collapse' : 'expand'" :size="16" />{{ expanded ? '收起画面' : '放大画面' }}</button>
    </header>
    <div class="media-tabs" role="group" aria-label="画面来源">
      <button type="button" :class="{active:mode === 'live'}" :aria-pressed="mode === 'live'" @click="selectMode('live')">实时视频<span v-if="videoUrl && !liveError && receiving" class="preview-dot" /></button>
      <button type="button" :class="{active:mode === 'snapshot'}" :aria-pressed="mode === 'snapshot'" @click="selectMode('snapshot')">最近快照<span v-if="imageUrl" class="snapshot-dot" /></button>
      <span class="camera-status">{{ stale ? '相机状态待同步' : snapshot?.status?.camera_online ? '相机在线' : '相机未就绪' }}</span>
    </div>
    <div ref="stage" class="media-stage" :class="{'has-image':activeURL && !failed}">
      <div class="stage-caption"><span class="stage-label"><i :class="{'is-live': mode === 'live' && !!videoUrl && !liveError && receiving}" />{{ mode === 'live' ? (receiving ? '实时预览' : '等待新画面') : '设备快照' }}</span><button type="button" class="fullscreen-button" :aria-label="fullscreen ? '退出全屏画面' : '全屏查看画面'" @click="toggleFullscreen"><UiIcon :name="fullscreen ? 'collapse' : 'expand'" :size="19" /></button></div>
      <!-- Keep one MJPEG element mounted when changing tabs or enlarging the layout. -->
      <img v-if="videoUrl" v-show="mode === 'live' && !liveError" :src="videoUrl" class="media-image" alt="设备实时相机画面" @error="liveError = true">
      <img v-if="imageUrl" v-show="mode === 'snapshot' && !stillError" :src="imageUrl" class="media-image" alt="设备上传的真实快照" @error="stillError = true">
      <div v-if="!activeURL || failed" class="media-empty" role="status">
        <span class="empty-camera"><UiIcon name="camera" :size="34" /></span>
        <strong>{{ failed ? '画面暂不可用' : mode === 'live' ? '等待开启现场画面' : '暂无完整快照' }}</strong>
        <p>{{ failed ? '请重新开启预览或等待设备上传新快照。' : mode === 'live' ? '设备相机就绪后，开启预览即可查看现场。' : '点击拍摄快照，设备完成上传后在这里查看。' }}</p>
      </div>
      <div class="stage-footer"><span>{{ snapshot?.device_code || '尚未选择设备' }}</span><span>{{ mode === 'live' ? 'LIVE VIEW' : 'SNAPSHOT' }}</span></div>
    </div>
    <div class="media-actions">
      <ElButton type="primary" :disabled="busy || !!startBlocked" :title="startBlocked" @click="emit('action','video/start')"><UiIcon name="play" :size="15" />开启预览</ElButton>
      <ElButton :disabled="busy || !deviceSelected" @click="emit('action','video/stop')">停止预览</ElButton>
      <ElButton :disabled="busy || !!captureBlocked" :title="captureBlocked" @click="emit('capture')"><UiIcon name="camera" :size="16" />拍摄快照</ElButton>
    </div>
    <dl class="media-telemetry">
      <div><dt>视频帧率</dt><dd>{{ stale ? '—' : snapshot?.video?.fps ?? 0 }}<small>fps</small></dd></div>
      <div title="设备上报的HTTP请求往返耗时，包含网络往返与云端处理；不是视频端到端延迟。"><dt>通信延迟（RTT）</dt><dd>{{ communicationDelay ?? '—' }}<small>ms</small></dd></div>
      <div title="最新画面距当前的估计时间：设备发送前耗时与云端组帧、缓存等待。不包含未知的网络传输及浏览器解码播放耗时；没有新画面时也会增加。"><dt>画面延迟（估算）</dt><dd>{{ stale ? '—' : snapshot?.video?.frame_age_ms ?? '—' }}<small>ms</small></dd></div>
      <div><dt>灯光状态</dt><dd class="lighting-value" :title="stale ? undefined : lighting?.state">{{ lightingState }}<small v-if="lightingPattern" :title="lighting?.pattern">{{ lightingPattern }}</small></dd></div>
      <div class="lighting-action"><ElButton :disabled="busy || !!lightingBlocked" :title="lightingBlocked" @click="emit('action','lighting-test')"><UiIcon name="light" :size="16" />灯带自检</ElButton><small :title="stale ? undefined : lighting?.test_status">{{ lightingTest }}</small></div>
    </dl>
    <p class="metric-note">画面延迟为画面新鲜度的估算，不含网络传输及播放耗时；无新画面时也会增加。通信延迟为设备上报的往返耗时。</p>
    <p v-if="snapshot?.upload" class="upload-progress" role="status">快照上传中 · {{ snapshot.upload.received_bytes }} / {{ snapshot.upload.total_bytes }} 字节</p>
    <p v-if="snapshot?.video?.transport === 'udp'" class="upload-progress" role="status">
      UDP {{ snapshot.video.receiver?.port ?? 8083 }} · {{ stale ? '状态待同步' : snapshot.video.receiver?.running ? '监听中' : '未监听' }}
      · 收包 {{ snapshot.video.udp?.packets ?? 0 }} · 完整帧 {{ snapshot.video.udp?.frames ?? 0 }}
      · 丢帧 {{ snapshot.video.udp?.dropped_frames ?? 0 }} · 无效包 {{ snapshot.video.udp?.invalid_packets ?? 0 }} · 过期包 {{ snapshot.video.udp?.stale_packets ?? 0 }}
      <span v-if="snapshot.video.receiver?.error"> · {{ snapshot.video.receiver.error }}</span>
      <span v-else-if="snapshot.video.enabled && !receiving"> · 尚未收到新鲜完整帧，请检查设备目标地址与 UDP 防火墙规则</span>
    </p>
    <p v-if="snapshot?.video?.app_udp" class="upload-progress" role="status">
      App UDP {{ snapshot.video.app_udp.port }} · {{ stale ? '状态待同步' : snapshot.video.app_udp.running ? '监听中' : '未监听' }}
      · 当前设备观看会话 {{ snapshot.video.app_udp.sessions }}
      <span v-if="snapshot.video.app_udp.error"> · {{ snapshot.video.app_udp.error }}</span>
    </p>
  </section>
</template>
<style scoped>
.media-panel { min-width:0; overflow:hidden; border:1px solid #ddd5e7; border-radius:16px; background:#fff; box-shadow:0 5px 24px #38264b06; }
.media-heading { display:flex; justify-content:space-between; align-items:center; gap:14px; padding:20px 22px 16px; }.media-title { display:flex; align-items:center; gap:12px; }.media-title p { font-size:11px; color:#8b7b99; margin:0 0 3px; letter-spacing:1px; }.media-title h2 { font-size:19px; margin:0; }.media-icon { display:grid; place-items:center; width:40px; height:40px; background:#f1eaf7; color:#784494; border-radius:11px; }
.expand-button { display:inline-flex; align-items:center; gap:7px; padding:8px 10px; background:#fff; border:1px solid #e7e0ed; border-radius:8px; color:#74617f; font-size:12px; cursor:pointer; }.expand-button:hover { background:#f7f2fb; color:#682785; }
.media-tabs { display:flex; gap:5px; align-items:center; padding:0 22px 14px; }.media-tabs button { display:inline-flex; align-items:center; gap:7px; padding:7px 12px; border:0; border-radius:7px; background:transparent; color:#8b7a97; cursor:pointer; font-size:13px; }.media-tabs button.active { color:#683682; background:#f0e9f6; font-weight:600; }.camera-status { margin-left:auto; font-size:11px; color:#8c7e96; }.preview-dot,.snapshot-dot { width:5px; height:5px; border-radius:50%; background:#33a784; }.snapshot-dot { background:#9d72b1; }
.media-stage { position:relative; isolation:isolate; aspect-ratio:16/10; width:calc(100% - 28px); min-height:340px; margin:0 14px; overflow:hidden; border:1px solid #33293f; border-radius:11px; background:radial-gradient(ellipse at 50% 40%,#292135 0,#18141f 70%); color:#ded5e8; }.media-stage::before { content:''; position:absolute; z-index:-1; inset:0; opacity:.28; background-image:linear-gradient(#8f78a414 1px,transparent 1px),linear-gradient(90deg,#8f78a414 1px,transparent 1px); background-size:38px 38px; }.media-image { display:block; position:absolute; width:100%; height:100%; inset:0; object-fit:contain; }.stage-caption { position:absolute; top:14px; left:16px; right:14px; z-index:2; display:flex; align-items:center; justify-content:space-between; gap:10px; }.stage-label { display:flex; align-items:center; gap:7px; border:1px solid #ffffff14; background:#20192bcc; border-radius:5px; padding:5px 9px; font-size:11px; color:#e4dcec; }.stage-label i { width:5px; height:5px; border-radius:50%; background:#a294af; }.stage-label i.is-live { background:#76d9b1; }.fullscreen-button { display:grid; place-items:center; width:32px; height:32px; background:#21192bcc; border:1px solid #ffffff24; border-radius:6px; color:#e4dcec; cursor:pointer; }.fullscreen-button:hover { background:#554065; }.stage-footer { position:absolute; bottom:14px; left:17px; right:17px; z-index:2; display:flex; justify-content:space-between; gap:10px; font-size:10px; letter-spacing:1px; color:#c1b1cc; pointer-events:none; text-shadow:0 1px 4px #000; }.media-empty { position:absolute; inset:54px 18px 44px; display:flex; flex-direction:column; align-items:center; justify-content:center; text-align:center; }.empty-camera { display:grid; place-items:center; width:74px; height:74px; margin-bottom:21px; border:1px solid #89749f38; border-radius:23px; background:#85709d0b; color:#a68db9; }.media-empty strong { color:#d3c7df; font-size:17px; font-weight:500; }.media-empty p { max-width:290px; font-size:12px; line-height:1.9; margin:12px 0 0; color:#9687a3; }
.media-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding:16px 22px; }.media-actions .el-button + .el-button { margin-left:0; }.media-actions .ui-icon,.lighting-action .ui-icon { margin-right:5px; }
.media-telemetry { display:grid; grid-template-columns:1fr 1fr 1.2fr 1.4fr 1.2fr; margin:0; padding:16px 22px; background:#fcfafe; border-top:1px solid #f0ebf4; gap:10px; }.media-telemetry dt { font-size:11px; color:#97859f; margin-bottom:7px; }.media-telemetry dd { margin:0; font-size:21px; line-height:1.3; color:#4a355a; font-variant-numeric:tabular-nums; }.media-telemetry dd small { font-size:11px; color:#98879f; margin-left:5px; }.media-telemetry .lighting-value { font-size:12px; line-height:1.8; overflow-wrap:anywhere; }.media-telemetry .lighting-value small { display:block; margin:3px 0 0; font-size:11px; font-weight:400; }.metric-note { margin:0; padding:0 22px 14px; font-size:11px; line-height:1.7; color:#8b7b99; background:#fcfafe; }.lighting-action { display:flex; align-items:flex-end; flex-direction:column; justify-content:center; gap:5px; }.lighting-action .el-button { height:30px; font-size:12px; }.lighting-action>small { font-size:10px; color:#98879f; }.upload-progress { margin:0; padding:10px 22px; font-size:12px; background:#f2ebf8; color:#78518e; }
.media-stage:fullscreen { margin:0; width:100vw; height:100dvh; aspect-ratio:auto; border:0; border-radius:0; background:#100c16; }.media-stage:fullscreen .stage-caption { top:24px; left:24px; right:24px; }.media-stage:fullscreen .stage-footer { bottom:24px; left:24px; right:24px; }
@media(min-width:641px) and (max-width:1100px) { .media-telemetry { grid-template-columns:repeat(3,minmax(0,1fr)); row-gap:16px; } }
@media(max-width:640px) { .media-heading { padding:17px 16px 14px; }.media-tabs { padding:0 16px 12px; }.media-tabs button { padding:7px 9px; }.camera-status { font-size:10px; }.media-stage { margin:0 10px; width:calc(100% - 20px); min-height:230px; }.media-empty strong { font-size:15px; }.empty-camera { width:55px; height:55px; border-radius:16px; margin-bottom:14px; }.media-empty p { font-size:11px; margin-top:8px; }.media-actions { padding:14px 16px; gap:6px; }.media-actions .el-button { padding:0 10px; font-size:12px; }.media-telemetry { padding:14px 16px; grid-template-columns:1fr 1fr; gap:16px; }.lighting-action { align-items:flex-start; }.media-stage:fullscreen { min-height:0; } }
</style>
