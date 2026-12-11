import type { Alarm, DeviceStatus, RoadEvent } from '../types'
import type { Marker } from '../map/adapter'
import { validCoordinate } from '../map/projection'
export function alarmLocation(alarm: Alarm, statuses: ReadonlyMap<number, DeviceStatus>, events: readonly RoadEvent[]) {
  const status = statuses.get(alarm.device_id)
  const point = status?.current_position
  if (point && validCoordinate(point.coordinates)) return { position: point.coordinates, source: '设备最后上报位置', recordedAt: status?.position_recorded_at ?? null }
  const event = events.find(row => row.id === alarm.event_id)
  if (event && validCoordinate(event.location.coordinates)) return { position: event.location.coordinates, source: '关联道路事件位置', recordedAt: null }
  return undefined
}
export function alarmMarkers(alarms: readonly Alarm[], statuses: ReadonlyMap<number, DeviceStatus>, events: readonly RoadEvent[]): Marker[] {
  return alarms.filter(row => row.status === 'open' || row.status === 'acknowledged').flatMap(alarm => {
    const location = alarmLocation(alarm, statuses, events)
    return location ? [{ id: alarm.id, kind: 'alarm' as const, label: alarm.title, position: location.position, status: location.source }] : []
  })
}
