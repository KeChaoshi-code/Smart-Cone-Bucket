export const coneStates: Record<string,string> = {
  created:'待编组', grouping:'编组中', ready:'已就绪', active:'作业中', returning:'回收中', completed:'已完成', paused:'已暂停', failed:'失败', aborted:'已中止',
  assigned:'已分配', following:'跟随中', parked:'已驻车', rejoining:'重新编队中', returned:'已回收', offline:'离线', tilted:'倾倒', displaced:'偏移', follow_lost:'跟随丢失',
}
export const coneActions: Record<string,readonly string[]> = {
  created:['start-grouping','abort'], grouping:['mark-ready','pause','abort'], ready:['start','pause','abort'],
  active:['start-return','pause','abort'], paused:['resume','start-return','abort','fail'], returning:['complete','pause','abort'],
}
export const coneActionLabels: Record<string,string> = { 'start-grouping':'开始编组', 'mark-ready':'登记就绪', start:'开始作业记录',
  'start-return':'登记开始回收', complete:'确认作业完成', abort:'登记中止', pause:'登记暂停', resume:'恢复作业记录', fail:'登记失败' }
export const coneHistoryLabels: Record<string,string> = { ...coneActionLabels, created:'创建作业', updated:'修改作业资料',
  'device-assigned':'调整设备编组', 'device-removed':'移除编组设备', 'park-confirmed':'现场驻车确认', 'rejoin-confirmed':'现场重新编队确认', 'member-status':'设备状态同步', control_session_started:'人工主控会话开始', control_session_ended:'人工主控会话结束' }
export const layoutLabels: Record<string,string> = { linear:'线形', taper:'渐变形态', enclosure:'围护形态', irregular:'不规则形态' }
