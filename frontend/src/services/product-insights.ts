import type { Alarm, ConeOperation, Device, DeviceStatus, RoadEvent, TriangleTask } from '../types'
import { validCoordinate } from '../map/projection'
const DAY = 86400000
export function eventCohort(events: readonly RoadEvent[], now: number) {
  return events.filter(event=>{const created=Date.parse(event.created_at);return event.event_status!=='invalid'&&Number.isFinite(created)&&created>=now-30*DAY&&created<=now})
}
export function outcomes(events: readonly RoadEvent[], now: number) {
  const cohort=eventCohort(events,now),closed=cohort.filter(e=>e.event_status==='closed')
  const durations=closed.flatMap(e=>{const end=Date.parse(e.closed_at||'');const start=Date.parse(e.created_at);return Number.isFinite(end)&&end>=start&&end<=now?[(end-start)/60000]:[]}).sort((a,b)=>a-b)
  const mid=Math.floor(durations.length/2)
  const median=durations.length?(durations.length%2?durations[mid]!:(durations[mid-1]!+durations[mid]!)/2):null
  return {total:cohort.length,closed:closed.length,rate:cohort.length?closed.length/cohort.length:null,medianMinutes:median,durationSamples:durations.length}
}
export function sourceBreakdown(events: readonly RoadEvent[], now: number) {
  const counts = new Map<string, number>()
  for (const event of eventCohort(events, now)) {
    const source = event.source || '未标注'
    counts.set(source, (counts.get(source) || 0) + 1)
  }
  return [...counts].sort(([a], [b]) => a.localeCompare(b)).map(([source, count]) => ({source, count}))
}
export function locationCoverage(devices: readonly Device[], statuses: ReadonlyMap<number,DeviceStatus>) {
  const enabled=devices.filter(d=>d.enabled)
  const located=enabled.filter(d=>{const point=statuses.get(d.id)?.current_position;return !!point&&validCoordinate(point.coordinates)}).length
  return {total:enabled.length,located,missing:enabled.length-located}
}
export function workQueue(events: readonly RoadEvent[], tasks: readonly TriangleTask[], operations: readonly ConeOperation[], now: number) {
  const ranks: Record<string,number>={critical:4,high:3,medium:2,low:1}
  const tasksByEvent=new Map<number,TriangleTask[]>(),operationsByEvent=new Map<number,ConeOperation[]>()
  for(const task of tasks){const rows=tasksByEvent.get(task.event_id)??[];rows.push(task);tasksByEvent.set(task.event_id,rows)}
  for(const operation of operations){const rows=operationsByEvent.get(operation.event_id)??[];rows.push(operation);operationsByEvent.set(operation.event_id,rows)}
  const openEvents=new Set(events.filter(e=>!['closed','invalid'].includes(e.event_status)).map(e=>e.id))
  const entries=events.flatMap(event=>{
    const eventTasks=tasksByEvent.get(event.id)??[],eventOperations=operationsByEvent.get(event.id)??[]
    const returned=event.event_status==='active'&&eventTasks.length+eventOperations.length>0&&eventTasks.every(t=>t.task_status==='completed')&&eventOperations.every(o=>o.operation_status==='completed')
    if (!['pending','closing'].includes(event.event_status)&&!returned) return []
    const age=now-Date.parse(event.created_at)
    return [{id:`event-${event.id}`,title:event.title,reason:event.event_status==='pending'?'待确认并激活':event.event_status==='closing'?'等待关闭复核':'设施任务已完成，待事件复核',overdue:event.event_status==='pending'&&Number.isFinite(age)&&age>=DAY,path:`/events/${event.id}`,priority:ranks[event.severity]||0,created:event.created_at}]
  })
  for(const task of tasks)if(['failed','rejected'].includes(task.task_status)&&openEvents.has(task.event_id))entries.push({id:`task-${task.id}`,title:task.task_code,reason:'任务未成功，请查看原因',overdue:false,path:`/triangle-tasks/${task.id}`,priority:3,created:task.created_at})
  for(const operation of operations)if(operation.operation_status==='failed'&&openEvents.has(operation.event_id))entries.push({id:`cone-${operation.id}`,title:operation.name,reason:'作业失败，请查看现场记录',overdue:false,path:`/cone-operations/${operation.id}`,priority:3,created:operation.created_at})
  return entries.sort((a,b)=>b.priority-a.priority||Number(b.overdue)-Number(a.overdue)||Date.parse(a.created)-Date.parse(b.created))
}
export function csvCell(value: string | number | null | undefined): string {
  let text=value==null?'':String(value)
  if(typeof value==='string'&&/^[\s\u0000-\u001f]*[=+@-]/.test(text))text="'"+text
  return '"'+text.replace(/"/g,'""')+'"'
}
export function eventEvidenceCsv(events: readonly RoadEvent[], now: number, snapshotAt?: string): string {
  const summary=outcomes(events,now)
  const rows:(string|number|null|undefined)[][]=[['统计口径','近30天新建且未作废的事件；云端记录，测试/演示记录未单独排除，不代表真实事故下降或硬件性能'],['导出时间',new Date(now).toISOString()],['最近业务数据同步',snapshotAt],['事件样本数',summary.total],['已关闭',summary.closed],['关闭比例',summary.rate===null?'暂无样本':`${(summary.rate*100).toFixed(1)}%`],['闭环耗时中位数（分钟）',summary.medianMinutes],['有效耗时样本数',summary.durationSamples],[],['事件编号','事件概况','道路','状态','类型代码','创建时间','关闭时间','经度WGS84','纬度WGS84','上报来源代码','车道']]
  for(const event of eventCohort(events,now))rows.push([event.event_code,event.title,event.road_name,event.event_status,event.event_type,event.created_at,event.closed_at,event.location.coordinates[0],event.location.coordinates[1],event.source||'未标注',event.lane])
  return '\uFEFF'+rows.map(row=>row.map(csvCell).join(',')).join('\r\n')
}
export function unresolvedAlarms(alarms: readonly Alarm[]) {return alarms.filter(a=>a.status==='open'||a.status==='acknowledged').length}
