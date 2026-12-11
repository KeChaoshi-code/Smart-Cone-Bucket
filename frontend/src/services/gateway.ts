import { accessToken, clearSession } from './auth'

export function controlId(): string {
  // getRandomValues also works on the project's plain HTTP IP:port entry.
  // randomUUID is restricted to secure contexts in browsers.
  return Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
}

export interface RouteStep { action: 'forward' | 'backward' | 'left' | 'right' | 'wait'; value: number }
export interface StopRequest {
  status: 'queued' | 'partial' | 'unavailable'
  command_id: string | null
  target_device_code: string
  unavailable_targets: {device_code: string; reason: string}[]
}
export interface GatewaySnapshot {
  device_code: string
  device_type: string
  online: boolean
  binding_code_configured?: boolean
  binding?: { status: 'bound' | 'unbound'; binding_id: number | null; user_id: number | null; device_acknowledged: boolean }
  age_s: number | null
  event_ack?: number
  cooperation?: { deploymentId?: string; state: string; index: number; nodes: Record<string, any>[]; task_id?: string | null; reason: string; task_phase?: string; executionMode?:'sequential'|'distance'; distance_state?:string; launch_distance_cm?:number; leader_travelled_cm?:number; follower_triggered?:boolean;group_command_id?:string;manual_used?:boolean;startup_suspended?:boolean;intervention_error?:string;stop_request?:StopRequest }
  status: Record<string, any> | null
  pending: Record<string, any> | null
  lighting_pending: Record<string, any> | null
  hold: Record<string, any> | null
  snapshot: { image_id: string; url: string; metadata: Record<string, unknown>; received_at: string } | null
  upload: { received_bytes: number; total_bytes: number } | null
  video: { enabled: boolean; frames: number; fps: number; frame_age_ms: number | null; transport?: 'http' | 'udp'
    udp?: {packets: number; frames: number; dropped_frames: number; invalid_packets: number; stale_packets: number}
    receiver?: {running: boolean; host: string; port: number; error: string}
    app_udp?: {running: boolean; port: number; error: string; sessions: number; frames_sent: number; datagrams_sent: number} }
  history: {command_id: string; action: string; status: string; at: string; receipts: {status: string; reason: string; at: string}[]}[]
}
export function routeBudget(steps: RouteStep[]): number {
  return steps.reduce((total, step) => total + (step.action === 'wait' ? step.value : Math.max(['left', 'right'].includes(step.action) ? 5000 : 12000, step.value * 120)) + 100, 0)
}
export function validRoute(steps: RouteStep[]): boolean {
  return steps.length >= 1 && steps.length <= 12 && steps.every(step => {
    const [low, high] = step.action === 'wait' ? [100, 10000] : ['left', 'right'].includes(step.action) ? [1, 180] : [1, 500]
    return ['forward', 'backward', 'left', 'right', 'wait'].includes(step.action) && Number.isInteger(step.value) && step.value >= low! && step.value <= high!
  }) && routeBudget(steps) <= 120000
}
export function controlBlockReason(snapshot: GatewaySnapshot | undefined, elapsedMs: number, action: string): string {
  if (!snapshot || elapsedMs < 0 || elapsedMs >= 3000) return '状态未同步或已超过3秒，请先刷新状态'
  if (!snapshot.online || snapshot.age_s == null || snapshot.age_s + elapsedMs / 1000 >= 8) return '设备未接入或超过8秒未通信'
  const status = snapshot.status || {}
  if (['preparing','leader_running','follower_starting','both_running','pausing','paused','resuming'].includes(status.distance_cooperation?.state) && !['stop','disarm','ping','video/start','video/stop'].includes(action)) return '距离协同执行中，只支持整组停止后重新规划'
  if (status.quarantined && ['arm', 'deploy', 'resume', 'retry'].includes(action)) return '目标已隔离，请先解除隔离'
  if (status.target_is_slave && ['forward','backward','left','right','snapshot','lighting-test','reset_encoders'].includes(action)) return '从锥桶通过主桶执行路线，不支持方向遥控、拍照或灯带自检'
  if (['pause','resume','retry','skip','rejoin'].includes(action)) {
    if (status.pause_capable !== true) return '目标固件尚未上报任务控制能力'
    const allowed: Record<string, string[]> = {pause:['deploying'],resume:['paused'],retry:['failed'],skip:['failed','paused','deploying'],rejoin:['skipped']}
    if (!allowed[action]?.includes(status.deployment_state)) return '当前目标状态不允许此操作'
    if (!status.deployment_id) return '目标尚未上报当前路线编号'
    return ''
  }
  const deploying = ['deploying','paused'].includes(status.deployment_state) || snapshot.pending?.action === 'deploy'
  if (deploying && !['video/start', 'video/stop'].includes(action)) return '路线待执行或执行中，请先停车或禁用控制'
  if (['forward','backward','left','right','deploy'].includes(action)) {
    if (status.armed !== true) return '请先启用控制，并等待设备确认'
    if (status.snapshot_busy) return '快照上传中，请等待完成'
    if (action === 'deploy' && (status.deployment_capable !== true || status.moving || snapshot.hold)) return '路线需要固件支持、设备停车且已结束按住遥控'
    if (action !== 'deploy' && status.hold_capable !== true) return '固件尚未上报按住遥控能力'
  }
  if (['snapshot','lighting-test'].includes(action) && (status.armed || status.moving || status.snapshot_busy || snapshot.hold)) return '请先停车并禁用控制，等待快照上传结束'
  if (action === 'lighting-test' && status.lamp_capable !== true) return '固件尚未上报灯带自检能力'
  if (['snapshot','video/start'].includes(action) && status.camera_online !== true) return '相机尚未上报在线'
  if (action === 'video/start' && status.video_capable !== true) return '固件尚未上报视频能力'
  if (action === 'arm' && (status.snapshot_busy || status.device_state === 'local_locked')) return '快照忙或设备本地锁定'
  if (action === 'reset_encoders' && status.moving) return '请先停车再清零编码器'
  return ''
}

export function targetSnapshot(snapshot: GatewaySnapshot | undefined, target: string): GatewaySnapshot | undefined {
  if (!snapshot || !target || target === snapshot.device_code) return snapshot
  const slave = snapshot.status?.slaves?.find((s: Record<string, any>) => s.device_code === target)
  if (!slave) return {...snapshot, online:false, status:{target_is_slave:true}}
  return {...snapshot, device_type:'slave_cone', online:snapshot.online && slave.online === true,
    pending:snapshot.pending?.target_device_code === target ? snapshot.pending : null,
    status:{...slave, target_is_slave:true, pause_capable:snapshot.status?.pause_capable,
      deployment_capable:snapshot.status?.deployment_capable, deployment_id:slave.task_id,
      deployment_state:slave.task_state ?? slave.state, deployment_step:slave.step, deployment_total:slave.total}}
}
export async function snapshotBlob(imageId: string, signal: AbortSignal): Promise<Blob> {
  const token = accessToken()
  const response = await fetch(`/api/v1/gateway/media/${encodeURIComponent(imageId)}.jpg`, {signal, headers: {Authorization: `Bearer ${token}`}, cache: 'no-store'})
  if (accessToken() !== token) throw new Error('会话已变化')
  if (response.status === 401) clearSession()
  if (!response.ok) throw new Error(`快照读取失败（${response.status}）`)
  return response.blob()
}
