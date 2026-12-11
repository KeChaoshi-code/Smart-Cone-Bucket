import type { PositionSample } from '../types'
import type { MapGeometry } from '../map/geometry'
import { validCoordinate } from '../map/projection'
export function trackGeometry(samples: readonly PositionSample[], id: string, kind: 'track'|'history', newestFirst=false): MapGeometry | undefined {
  if(samples.length<2 || samples.some(sample=>!validCoordinate(sample.position.coordinates))) return undefined
  const ordered=newestFirst ? [...samples].reverse() : samples
  return {id,kind,label:kind==='track'?'主锥桶实际作业轨迹':'设备历史轨迹',geometry:{type:'LineString',coordinates:ordered.map(sample=>sample.position.coordinates)}}
}
export function trackTimeQuery(start:string,end:string): string {
  const lower=new Date(start);const upper=new Date(end)
  if(!Number.isFinite(lower.getTime()) || !Number.isFinite(upper.getTime()) || lower>upper) throw new Error('请选择有效的轨迹时间范围')
  return new URLSearchParams({start_time:lower.toISOString(),end_time:upper.toISOString(),limit:'1000'}).toString()
}
