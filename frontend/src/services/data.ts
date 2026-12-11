import { acceptsRecord, mergeRecords, timestampOrder } from './record-order'
import { readonly, reactive, watch } from 'vue'
import { session, accessToken } from './auth'
import { allPages, api, ApiError } from './api'
import type { Alarm, ConeOperation, Device, DeviceStatus, RoadEvent, TriangleTask } from '../types'
import type { RealtimeMessage } from './realtime-connection'
const state = reactive({ alarms: [] as Alarm[], operations: [] as ConeOperation[], tasks: [] as TriangleTask[], devices: [] as Device[], events: [] as RoadEvent[], statuses: new Map<number, DeviceStatus>(), loading: false, error: '', statusErrors: 0, updatedAt: '' })
export const data = readonly(state)
function mergeStatus(old: DeviceStatus | undefined, next: DeviceStatus): DeviceStatus {
  if (!acceptsRecord(old, next)) return old!
  if (old && timestampOrder(old.position_recorded_at) > timestampOrder(next.position_recorded_at)) {
    // Coordinates and their sampled measurements must remain one coherent record.
    return { ...next, current_position: old.current_position, position_recorded_at: old.position_recorded_at,
      speed: old.speed, heading: old.heading, position_accuracy: old.position_accuracy }
  }
  return next
}
let active: AbortController | undefined
let pending: RealtimeMessage[] = []
let overflow = false
let resyncRequested = false
function reset() {
  active?.abort(); active = undefined; pending = []; overflow = false; resyncRequested = false
  state.operations = []; state.tasks = []; state.devices = []; state.events = []; state.statuses = new Map(); state.loading = false; state.error = ''; state.statusErrors = 0; state.updatedAt = ''
  state.alarms = []
}
export async function refresh() {
  if (!accessToken()) return
  if (state.loading) { resyncRequested = true; return }
  const controller = new AbortController(); active = controller
  state.loading = true; state.error = ''; pending = []; overflow = false
  try {
    const [devices, events, tasks, operations, alarms] = await Promise.all([allPages<Device>('/api/v1/devices', controller.signal), allPages<RoadEvent>('/api/v1/events', controller.signal), allPages<TriangleTask>('/api/v1/triangle-tasks', controller.signal), allPages<ConeOperation>('/api/v1/cone-operations', controller.signal), allPages<Alarm>('/api/v1/alarms', controller.signal)])
    const statuses = new Map<number, DeviceStatus>()
    let failures = 0, legacy = false
    try {
      const rows = await allPages<DeviceStatus>('/api/v1/device-statuses', controller.signal)
      const deviceIds = new Set(devices.map(device=>device.id))
      for (const row of rows) {
        if (!Number.isSafeInteger(row.device_id)) throw new Error('设备状态列表格式无效')
        if (deviceIds.has(row.device_id)) statuses.set(row.device_id,mergeStatus(statuses.get(row.device_id),row))
      }
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) throw error
      if (error instanceof ApiError && error.status === 404) legacy=true
      else {
        if (controller.signal.aborted) throw error
        statuses.clear(); failures=devices.length
        for (const device of devices) {const old=state.statuses.get(device.id);if(old)statuses.set(device.id,old)}
      }
    }
    if (legacy) {
      let cursor = 0
      await Promise.all(Array.from({ length: Math.min(6, devices.length) }, async () => {
        while (cursor < devices.length && !controller.signal.aborted) {
          const device = devices[cursor++]!
          try { statuses.set(device.id, await api<DeviceStatus>(`/api/v1/devices/${device.id}/status`, { signal: controller.signal })) }
          catch (error) {
            if (error instanceof ApiError && error.status === 401) throw error
            if (!(error instanceof ApiError && error.status === 404)) {
              failures++
              // A temporary failed read is not evidence that the device lost its
              // position. Keep the last known status and show the incomplete-data notice.
              const old = state.statuses.get(device.id)
              if (old) statuses.set(device.id, old)
            }
          }
        }
      }))
    }
    if (active !== controller || controller.signal.aborted) return
    state.tasks = mergeRecords(tasks, state.tasks); state.devices = mergeRecords(devices, state.devices); state.events = mergeRecords(events, state.events)
    state.operations = mergeRecords(operations, state.operations)
    state.alarms = mergeRecords(alarms, state.alarms)
    for (const [id, status] of statuses) {
      const old = state.statuses.get(id)
      statuses.set(id, mergeStatus(old, status))
    }
    state.statuses = statuses
    state.statusErrors = failures; state.updatedAt = new Date().toISOString()
  } catch (error) {
    if (active === controller && !controller.signal.aborted) state.error = error instanceof Error ? error.message : '数据加载失败'
  } finally {
    if (active === controller) {
      state.loading = false
      const buffered = pending; pending = []
      for (const message of buffered) applyRealtime(message)
      if ((overflow || resyncRequested) && accessToken()) { overflow = false; resyncRequested = false; void refresh() }
    }
  }
}
watch(session, () => { reset(); if (session.value) void refresh() }, { immediate: true })

export function applyRealtime(message: RealtimeMessage) {
  if (!accessToken()) return
  if (state.loading) {
    if (pending.length < 512) pending.push(message)
    else overflow = true
    return
  }
  const value = message.data
  const device = value.device as Device | undefined
  if (device && Number.isSafeInteger(device.id)) {
    const index = state.devices.findIndex(item => item.id === device.id)
    if (index < 0) state.devices.push(device)
    else if (acceptsRecord(state.devices[index], device)) state.devices[index] = device
  }
  const status = (value.status ?? value.current_status) as DeviceStatus | undefined
  if (status && Number.isSafeInteger(status.device_id)) {
    const old = state.statuses.get(status.device_id)
    state.statuses.set(status.device_id, mergeStatus(old, status))
  }
  const event = value.event as RoadEvent | undefined
  if (event && Number.isSafeInteger(event.id)) {
    const index = state.events.findIndex(item => item.id === event.id)
    if (index < 0) state.events.unshift(event)
    else if (acceptsRecord(state.events[index], event)) state.events[index] = event
  }
  const task = value.triangle_task as TriangleTask | undefined
  if (task && Number.isSafeInteger(task.id)) {
    const index = state.tasks.findIndex(item => item.id === task.id)
    if (index < 0) state.tasks.unshift(task)
    else if (acceptsRecord(state.tasks[index], task)) state.tasks[index] = task
  }
  if (state.updatedAt) state.updatedAt = message.timestamp
  const operation = value.cone_operation as ConeOperation | undefined
  if (operation && Number.isSafeInteger(operation.id)) {
    const index = state.operations.findIndex(item => item.id === operation.id)
    if (index < 0) state.operations.unshift(operation)
    else if (acceptsRecord(state.operations[index], operation)) state.operations[index] = operation
  }
  const alarm = value.alarm as Alarm | undefined
  if (alarm && Number.isSafeInteger(alarm.id)) {
    const index = state.alarms.findIndex(item => item.id === alarm.id)
    if (index < 0) state.alarms.unshift(alarm)
    else if (acceptsRecord(state.alarms[index], alarm)) state.alarms[index] = alarm
  }
}
