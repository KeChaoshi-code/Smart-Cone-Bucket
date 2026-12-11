import type { Device, DeviceStatus, RoadEvent } from '../types'
export const labels: Record<string, string> = {
  triangle: '三角警示牌', master_cone: '主锥桶', slave_cone: '从锥桶',
  admin: '管理员', operator: '操作员', viewer: '只读用户',
  online: '在线', offline: '离线', unknown: '未知', standby: '待命', deploying: '布设中', deployed: '已布设',
  manual_control: '现场人工主控', following: '本地跟随中', parked: '已驻车', rejoining: '重新编队中', assigned: '已编组', tilted: '倾倒', displaced: '偏移', follow_lost: '跟随丢失',
  returning: '回收中', returned: '已回收', working: '作业中', moving: '移动中', operating: '运行中',
  pending: '待处理', active: '活动中', closing: '待关闭', closed: '已关闭', invalid: '已作废',
  low: '低', medium: '中', high: '高', critical: '紧急',
  vehicle_breakdown: '车辆故障', traffic_accident: '交通事故', road_maintenance: '道路养护', facility_repair: '设施抢修', temporary_construction: '临时施工', other: '其他',
  created: '创建', updated: '修改', activate: '激活', 'request-close': '请求关闭', close: '关闭', invalidate: '作废',
}
export const label = (value: string | null | undefined) => value ? labels[value] ?? value : '未提供'
export const formatTime = (value: string | null | undefined) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '暂无记录'
const quiet = new Set(['unknown', 'normal', 'ok', 'healthy', 'none', 'clear', 'safe', 'off', '0', ''])
export function abnormal(status: DeviceStatus | null | undefined) {
  return !!status && (!quiet.has(status.health_status) || !quiet.has(status.warning_state))
}
export function metrics(devices: Device[], statuses: Map<number, DeviceStatus>, events: RoadEvent[]) {
  const enabled = new Set(devices.filter(device=>device.enabled!==false).map(device=>device.id))
  const values = [...statuses].filter(([id])=>enabled.has(id)).map(([,status])=>status)
  return [
    { title: '设备总数', value: devices.length, note: '已登记的全部设备' },
    { title: '在线设备', value: values.filter(s => s.online_status === 'online').length, note: '后端最后上报的在线标记' },
    { title: '工作设备', value: values.filter(s => ['deploying', 'deployed', 'returning', 'working', 'moving', 'operating', 'manual_control', 'following', 'parked', 'rejoining'].includes(s.work_status)).length, note: '布设、作业或回收状态' },
    { title: '异常设备', value: values.filter(abnormal).length, note: '已上报健康或警示异常' },
    { title: '活动事件', value: events.filter(e => e.event_status === 'active').length, note: '正在处置的道路风险' },
    { title: '待处理事件', value: events.filter(e => e.event_status === 'pending').length, note: '等待确认并激活' },
  ]
}
