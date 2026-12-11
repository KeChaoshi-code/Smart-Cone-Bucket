export const alarmLabels: Record<string, string> = {
  device_offline: '设备离线', low_battery: '设备低电量', position_abnormal: '定位异常', communication_error: '设备通信异常', sensor_error: '传感器异常',
  triangle_task_failed: '三角牌任务失败', triangle_out_of_area: '三角牌越界', triangle_return_failed: '三角牌回收失败',
  master_cone_offline: '主锥桶离线', slave_cone_offline: '从锥桶离线', cone_tilted: '锥桶倾倒', cone_displaced: '锥桶偏移',
  master_control_link_lost: '现场主控链路丢失', slave_follow_lost: '从锥桶跟随丢失', follow_distance_abnormal: '实际跟随间距异常', cone_rejoin_failed: '从锥桶重新编队失败',
  open: '待处理', acknowledged: '已知悉', resolved: '条件已恢复', closed: '已关闭', acknowledge: '确认知悉', resolve: '核验恢复', close: '关闭告警',
}
export const historyLabels: Record<string, string> = {
  identified: '设备识别登记', bound: '用户绑定设备', unbound: '解除设备绑定', binding_assigned: '管理员设置绑定',
  created: '创建', updated: '资料修改', initialized: '首次配置', login: '登录', credential_issued: '凭证签发或轮换', credential_revoked: '凭证撤销',
  start: '开始执行', 'start-grouping': '开始编组', 'mark-ready': '编组就绪', 'request-return': '申请回收', 'start-return': '开始回收', complete: '作业完成',
  deploying: '开始布设', deployed: '到位确认', returning: '开始回收', completed: '回收完成', rejected: '设备拒绝', paused: '设备暂停', aborted: '设备中止', failed: '设备失败',
  pause: '现场暂停登记', resume: '现场恢复登记', fail: '失败登记', abort: '中止登记',
  'park-confirmed': '现场驻车确认', 'rejoin-confirmed': '现场重新编队', 'member-status': '成员状态变化',
  'device-assigned': '设备编组调整', 'device-removed': '成员移除', control_session_started: '人工主控会话开始', control_session_ended: '人工主控会话结束',
  alarm_created: '告警产生', alarm_resolved: '告警条件恢复', alarm_acknowledge: '告警知悉', alarm_resolve: '告警恢复确认', alarm_close: '告警关闭', alarm_report: '现场异常报告',
}
export function alarmActions(status: string): string[] {
  if (status === 'open') return ['acknowledge', 'resolve']
  if (status === 'acknowledged') return ['resolve']
  if (status === 'resolved') return ['close']
  return []
}
export const evidenceLabels: Record<string, string> = { heartbeat: '云端心跳', battery: '设备电量', position: '实际定位', member: '成员状态', 'control-link': '现场主控链路', 'follow-link': '本地跟随链路', spacing: '实测跟随间距', task: '任务执行结果', 'status-warning': '设备警示状态', 'device-report': '设备现场报告' }
