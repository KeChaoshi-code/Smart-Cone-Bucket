<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElButton } from 'element-plus'
import type { GatewaySnapshot } from '../services/gateway'
const props = defineProps<{ snapshot?: GatewaySnapshot; busy: boolean; stale: boolean }>()
const emit = defineEmits<{control:[value:Record<string,unknown>]; jog:[value:Record<string,unknown>]; interaction:[]}>()
const acceptSkipped = ref(false)
const positionConfirmed = ref(false)
const jogTarget = ref('')
const plan = computed(() => props.snapshot?.cooperation)
const distance = computed(() => plan.value?.executionMode === 'distance')
const intervention = computed(() => distance.value && props.snapshot?.status?.manual_intervention_capable === true && props.snapshot?.status?.slaves?.[0]?.intervention_capable === true)
const pauseReady = computed(() => intervention.value && plan.value?.state === 'paused' && props.snapshot?.status?.distance_cooperation?.state === 'paused' && props.snapshot?.status?.distance_cooperation?.pause_ready === true)
const motionActive = computed(() => props.snapshot?.status?.distance_cooperation?.manual_active === true || props.snapshot?.status?.moving === true || props.snapshot?.status?.slaves?.some((s:Record<string,unknown>) => s.moving === true || s.manual_active === true) || props.snapshot?.pending?.action === 'jog' || props.snapshot?.history?.some(item => item.action === 'jog' && ['queued','accepted'].includes(item.status)))
const requiresPosition = computed(() => plan.value?.manual_used === true || props.snapshot?.status?.distance_cooperation?.manual_used === true)
watch(() => [plan.value?.deploymentId,plan.value?.state,plan.value?.manual_used,props.snapshot?.status?.distance_cooperation?.manual_active,props.snapshot?.history?.find(item => item.action === 'jog')?.command_id].join('|'), () => {positionConfirmed.value=false})
function jog(direction:string) {
  if (!pauseReady.value || props.busy || props.stale || (direction !== 'stop' && motionActive.value)) return
  positionConfirmed.value=false
  emit('interaction')
  emit('jog',{direction,duration_ms:200,pwm:70,target_device_code:jogTarget.value || props.snapshot?.device_code,task_id:plan.value?.group_command_id})
}
const distanceLabels:Record<string,string>={queued:'等待设备接收整组路线',preparing:'等待主桶启用从桶',leader_running:'主桶先行 · 从桶等待阈值',follower_starting:'已达到阈值 · 等待从桶启动确认',both_running:'两桶执行各自路线',pausing:'正在等待两车暂停确认',paused:'两车已暂停 · 可选择单桶点动',resuming:'正在等待两车恢复确认',completed:'两桶路线完成',aborted:'整组已中止'}
const active = computed(() => !!plan.value && !['idle','deployment_verified','recovery_verified','aborted','cancelled'].includes(plan.value.state))
const stateLabels:Record<string,string> = {idle:'尚未开始',ready:'待启动',preparing:'自动准备控制状态',arming:'等待启用确认',running:'路线执行中',paused:'已暂停',pause_pending:'等待暂停确认',resume_pending:'等待恢复确认',retry_pending:'等待重试确认',skip_pending:'等待停车隔离确认',blocked:'异常阻断',aborted:'已中止',awaiting_deployment_verification:'布设动作结束 · 等待确认',awaiting_recovery_verification:'回收动作结束 · 等待确认',deployment_verified:'布设阶段已确认',recovery_verified:'回收阶段已确认'}
const reasonLabels:Record<string,string> = {encoder_stall:'编码器检测到车轮堵转，请检查电机、车轮和编码器后重试',target_offline:'当前目标离线，等待设备恢复后重新规划',next_target_not_ready:'下一台设备尚未就绪，请检查在线、停车与隔离状态',command_expired:'指令接收超时，请检查网络后重新规划',command_rejected:'设备拒绝指令，请核对消息链路中的回执原因',gateway_or_server_restarted:'主桶或云端会话已重启，请重新启动路线',target_restarted:'目标设备已重启，请重新启动路线',device_or_server_restarted:'设备或云端会话已重启，请重新启动路线',operator_stopped:'本次接力已由操作者停止'}
function control(action:string) {emit('interaction');emit('control',{action,confirmed:true,accept_skipped:acceptSkipped.value,position_confirmed:action === 'resume' && positionConfirmed.value});positionConfirmed.value=false}
</script>
<template>
  <section v-if="snapshot?.device_type === 'master_cone' && (snapshot?.status?.cooperation_capable || active || plan?.stop_request)" class="cooperation-panel panel">
    <header><div><p class="section-kicker">锥桶协同</p><h2>{{ distance ? '距离协同状态' : '主从接力状态' }}</h2></div><span class="plan-state">{{ stale ? '状态待同步' : stateLabels[plan?.state || 'idle'] || plan?.state }}</span></header>
    <p class="explanation">在下方路线编辑器选择执行方式。新版距离协同由主桶达到先行里程后本地启动从桶；顺序接力则在主桶完成并停车后启动从桶。</p>
    <p v-if="distance && plan" class="explanation">{{ distanceLabels[plan.distance_state || 'queued'] || plan.distance_state }} · 主桶先行 {{ plan.launch_distance_cm }} 厘米 · 已行路径 {{ ((plan.leader_travelled_cm || 0)/100).toFixed(2) }} 米（编码器估算）。{{ intervention ? '支持整组暂停后调整单桶；人工点动不计入自动路线里程。' : '人工干预需同时升级主从桶至 r8。' }}</p>
    <section v-if="intervention && active" class="intervention-tools">
      <div class="tool-heading"><strong>暂停与人工调整</strong><span>每次点动 200 毫秒 · 自动停车</span></div>
      <p>先暂停整组，待两车确认停车后选择一台调整。位姿暂不可用，请现场核对位置与朝向，再恢复剩余路线。</p>
      <div class="cooperation-actions"><ElButton :disabled="busy || stale || !['running','arming','preparing'].includes(plan?.state || '') || plan?.startup_suspended" @click="control('pause')">暂停整组</ElButton><ElButton :disabled="busy || stale || (!pauseReady && !plan?.startup_suspended) || motionActive || (requiresPosition && !positionConfirmed)" type="primary" @click="control('resume')">恢复剩余路线</ElButton></div>
      <p v-if="plan?.startup_suspended">启动已暂停，路线尚未下发；点击恢复后继续准备。</p>
      <div v-if="pauseReady" class="jog-layout">
        <label>调整设备<select v-model="jogTarget" :disabled="motionActive || busy"><option value="">{{ snapshot?.device_code }}（主桶）</option><option v-for="node in plan?.nodes.filter(n => n.target_device_code !== snapshot?.device_code)" :key="node.target_device_code" :value="node.target_device_code">{{ node.target_device_code }}（从桶）</option></select></label>
        <div class="jog-pad"><ElButton class="jog-forward" :disabled="busy || stale || motionActive" @click="jog('forward')">前进</ElButton><ElButton :disabled="busy || stale || motionActive" @click="jog('left')">左转</ElButton><ElButton type="warning" plain :disabled="stale" @click="jog('stop')">停止点动</ElButton><ElButton :disabled="busy || stale || motionActive" @click="jog('right')">右转</ElButton><ElButton class="jog-back" :disabled="busy || stale || motionActive" @click="jog('backward')">后退</ElButton></div>
        <label class="position-confirm"><input v-model="positionConfirmed" type="checkbox" :disabled="motionActive">已现场确认两车位置与朝向适合继续剩余路线</label>
      </div>
      <p v-if="plan?.intervention_error" class="plan-reason">操作未完成：{{ plan.intervention_error }}。请核对设备回执后重试。</p>
    </section>
    <ol v-if="plan?.nodes?.length" class="plan-nodes"><li v-for="(node,index) in plan.nodes" :key="node.target_device_code" :class="{current:index === plan.index || node.result==='running'}"><span class="node-index">{{ index + 1 }}</span><div><strong>{{ node.target_device_code }}</strong><small>{{ node.result === 'arrived' ? '动作完成并停车' : plan?.state === 'paused' ? '自动路线已暂停' : node.result === 'running' && active ? '路线执行中' : node.result === 'skipped_manual' ? '已停车隔离 · 待处置核验' : !active ? '未执行 / 已中止' : distance && index===1 ? '等待启动阈值或设备回执' : index === plan.index ? stateLabels[plan.state] || plan.state : '等待前序设备' }}</small></div><code>{{ node.task_id || '尚无路线指令' }}</code></li></ol>
    <p v-if="plan?.reason" class="plan-reason">{{ reasonLabels[plan.reason] || plan.reason }}</p>
    <p v-if="plan?.state === 'aborted' && plan.stop_request" class="plan-reason">任务已取消，占用已释放。{{ plan.stop_request.status === 'queued' ? '停车指令已入队，请核对设备回执及实际停车状态。' : '停车指令未能全部入队，请现场确认停车；取消任务不代表设备已经停车。' }}</p>
    <div v-if="active" class="cooperation-actions"><template v-if="!distance"><ElButton :disabled="busy || stale || plan?.state !== 'running'" @click="control('pause')">暂停当前目标</ElButton><ElButton :disabled="busy || stale || plan?.state !== 'paused'" @click="control('resume')">继续执行</ElButton><ElButton :disabled="busy || stale || plan?.state !== 'blocked' || !plan.task_id" @click="control('retry')">重试剩余动作</ElButton></template><ElButton type="danger" plain @click="control('stop')">{{ distance ? '停止整组并取消任务' : '中止接力并停车' }}</ElButton></div>
    <div v-if="plan?.state?.startsWith('awaiting_')" class="verification"><label v-if="plan.nodes.some(node => node.result === 'skipped_manual')"><input v-model="acceptSkipped" type="checkbox">已核验跳过设备的现场处置</label><ElButton type="success" :disabled="busy || stale || (plan.nodes.some(node => node.result === 'skipped_manual') && !acceptSkipped)" @click="control('verify')">确认本阶段现场完成</ElButton></div>
    <details><summary>异常跳过说明</summary><p>跳过仅针对异常阻断的从桶。请在 App 完成处置与安全确认；云端还需收到设备的停车隔离回执后才会启动下一台。离线不等于停车。</p></details>
  </section>
</template>
<style scoped>
.intervention-tools{margin:16px 0;padding:18px;border:1px solid #d7dfe8;border-radius:12px;background:#f6f9fc}.tool-heading{display:flex;gap:12px;justify-content:space-between;flex-wrap:wrap}.tool-heading span,.intervention-tools p{font-size:12px;color:#62738a;line-height:1.8}.jog-layout{display:grid;gap:16px}.jog-layout label{display:flex;gap:10px;align-items:center;font-size:13px;flex-wrap:wrap}.jog-pad{display:grid;grid-template-columns:repeat(3,minmax(0,105px));gap:8px;justify-content:center}.jog-pad .el-button{margin:0;padding:10px 6px}.jog-forward{grid-column:2}.jog-pad .jog-forward+button{grid-column:1}.jog-back{grid-column:2}.position-confirm{line-height:1.7}.cooperation-panel{padding:24px;border:1px solid #ded8ed;border-radius:14px;background:linear-gradient(125deg,#fff,#f7f5fc)}header{display:flex;justify-content:space-between;gap:16px;align-items:center}h2{font-size:18px;margin:5px 0}.section-kicker{font-size:11px;letter-spacing:2px;color:#8b6d9d;margin:0}.plan-state{padding:7px 12px;background:#eee8f6;border-radius:20px;color:#69517d;font-size:12px}.explanation,details p{color:#82758e;font-size:12px;line-height:1.8}.cooperation-config,.cooperation-actions,.verification{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin:16px 0}.cooperation-config label,.verification label{display:flex;align-items:center;gap:7px;font-size:12px;color:#695979}select{padding:7px;border:1px solid #ded5e9;border-radius:7px;background:white;color:#695979}.plan-nodes{list-style:none;padding:0;display:grid;gap:8px}.plan-nodes li{display:flex;align-items:center;gap:12px;padding:13px;border:1px solid #ebe5f2;border-radius:9px;background:#fff}.plan-nodes li.current{border-color:#aa8ac4}.node-index{display:grid;place-items:center;border-radius:50%;width:28px;height:28px;background:#f0eaf7;color:#795a91;font-size:12px}.plan-nodes strong,.plan-nodes small{display:block;font-size:12px}.plan-nodes small{margin-top:4px;color:#92849b}.plan-nodes code{margin-left:auto;font-size:11px;color:#9b8ca4;overflow-wrap:anywhere}.plan-reason{color:#b5684d;font-size:12px}.cooperation-actions .el-button{margin:0}.verification{border-top:1px solid #e8e0ef;padding-top:16px}details{font-size:12px;color:#947fa3}summary{cursor:pointer}@media(max-width:760px){.cooperation-panel{padding:18px}.plan-nodes code{display:none}header{align-items:flex-start}.plan-state{max-width:50%;white-space:normal}}
</style>
