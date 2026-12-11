export type DeviceType = 'triangle' | 'master_cone' | 'slave_cone'
export type Role = 'admin' | 'operator' | 'viewer'
export type AccountType = 'web' | 'app' | 'both'
export interface User { id: number; username: string; role: Role; account_type?: AccountType }
export interface Point { type: 'Point'; coordinates: readonly [number, number] }
export interface Device { id: number; device_code: string; name: string; device_type: DeviceType; enabled: boolean; created_at: string; updated_at: string }
export interface DeviceStatus {
  updated_at: string; device_id: number; online_status: string; work_status: string; battery: number | null
  health_status: string; warning_state: string; last_heartbeat_at: string | null
  current_position: Point | null; position_recorded_at: string | null
  speed: number | null; heading: number | null; position_accuracy: number | null
}
export interface RoadEvent {
  source?: string
  lane?: number | null
  id: number; event_code: string; event_type: string; event_status: string
  title: string; description: string | null; severity: string; created_at: string; updated_at: string
  location: Point; geometry: unknown; road_name: string | null
  closed_at?: string | null
}
export interface EventHistory { id: number; action: string; old_status: string | null; new_status: string | null; description: string | null; created_at: string }
export interface TriangleTask {
  revision: number; id: number; task_code: string; device_id: number; event_id: number
  road_scene: string; traffic_direction: string; target_distance_m: number
  target_position: Point; actual_position: Point | null; task_status: string
  created_at: string; started_at: string | null; deployed_at: string | null
  return_requested_at: string | null; returned_at: string | null; completed_at: string | null
  failure_reason: string | null; position_error_m: number | null; event_target_distance_m: number
}

export interface ObservedLine { type: 'LineString'; coordinates: readonly (readonly [number, number])[] }
export interface ObservedPolygon { type: 'Polygon'; coordinates: readonly (readonly (readonly [number, number])[])[] }
export type ObservedGeometry = ObservedLine | ObservedPolygon
export interface ConeMember {
  id: number; operation_id: number; device_id: number; role: 'master' | 'slave'; sequence_no: number; revision: number
  follow_spacing_m: number | null; effective_follow_spacing_m: number | null; device_operation_status: string
  parked_position: Point | null; parked_recorded_at: string | null; parked_at: string | null
  rejoined_at: string | null; returned_at: string | null; report_recorded_at: string | null
  communication_quality: number | null; position_accuracy: number | null; failure_reason: string | null
  control_mode: 'manual_app' | 'idle' | null; control_link_status: 'connected' | 'lost' | 'unknown' | null
  follow_link_status: 'connected' | 'lost' | 'unknown' | null; actual_follow_spacing_m: number | null
}
export interface ConeOperation {
  id: number; operation_code: string; name: string; event_id: number; master_device_id: number; operation_status: string; revision: number
  default_follow_spacing_m: number; speed_limit_mps: number; layout_label: string | null
  actual_geometry: ObservedGeometry | null; geometry_recorded_at: string | null; members: readonly ConeMember[]
  paused_from: string | null; failure_reason: string | null; created_at: string; updated_at: string
  started_at: string | null; active_at: string | null; returning_at: string | null; completed_at: string | null
}
export interface PositionSample { id: number; device_id: number; position: Point; recorded_at: string }
export interface ConeHistory {
  id: number; action: string; device_id: number | null; actor_type: string; actor_id: number
  old_status: string | null; new_status: string | null; details: Record<string, unknown>; created_at: string
}
export interface Alarm {
  id: number; alarm_code: string; alarm_type: string; severity: string; device_id: number
  event_id: number | null; cone_operation_id: number | null; triangle_task_id: number | null
  status: 'open' | 'acknowledged' | 'resolved' | 'closed'; revision: number; title: string; description: string | null
  details: Record<string, unknown>; observed_at: string; created_at: string; updated_at: string
  acknowledged_at: string | null; resolved_at: string | null; closed_at: string | null
}
export interface TimelineEntry {
  id: string; event_id: number; type: string; action: string; occurred_at: string; source_id: number
  device_id: number | null; triangle_task_id: number | null; cone_operation_id: number | null; alarm_id: number | null
  actor_type: string | null; actor_id: number | null; old_status: string | null; new_status: string | null
  description: string | null; details: Record<string, unknown>
}
export interface TaskHistoryEntry {
  id: number; task_id: number; action: string; old_status: string | null; new_status: string | null
  actor_type: string; actor_id: number | null; description: string | null; details: Record<string, unknown>; created_at: string
}
export interface OperationLog {
  id: number; actor_type: string; actor_id: number | null; action: string; resource_type: string; resource_id: number | null
  result: string; description: string | null; details: Record<string, unknown>; created_at: string
}
