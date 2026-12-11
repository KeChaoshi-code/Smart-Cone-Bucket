import { allPages, api } from './api'
import type { Device, User } from '../types'

export interface BindingUser extends User { enabled: boolean }
export interface DeviceBinding {
  binding_id: number
  binding_status: 'active' | 'inactive'
  user: Pick<User, 'id' | 'username'>
  device: Pick<Device, 'id' | 'device_code' | 'device_type'>
  created_at: string
  updated_at: string
}
export interface BindingSnapshot { users: BindingUser[]; devices: Device[]; bindings: DeviceBinding[] }
export interface BindingChange {
  user_id: number; device_id: number
  expected_user_binding_id: number | null; expected_device_binding_id: number | null
}
export function canBind(device: Device) { return device.enabled && ['triangle', 'master_cone'].includes(device.device_type) }
export function bindingChange(bindings: DeviceBinding[], userId: number, deviceId: number): BindingChange {
  if (![userId, deviceId].every(id => Number.isSafeInteger(id) && id > 0)) throw new Error('请选择用户和设备')
  return {
    user_id: userId, device_id: deviceId,
    expected_user_binding_id: bindings.find(row => row.binding_status === 'active' && row.user.id === userId)?.binding_id ?? null,
    expected_device_binding_id: bindings.find(row => row.binding_status === 'active' && row.device.id === deviceId)?.binding_id ?? null,
  }
}
export function replacedBindings(bindings: DeviceBinding[], userId: number, deviceId: number) {
  return bindings.filter(row => row.binding_status === 'active' &&
    (row.user.id === userId || row.device.id === deviceId) && !(row.user.id === userId && row.device.id === deviceId))
}
export function matchingDevices(snapshot: BindingSnapshot, search = '', type = '', state = '') {
  const active = new Map(snapshot.bindings.filter(row => row.binding_status === 'active').map(row => [row.device.id, row]))
  const query = search.trim().toLocaleLowerCase()
  return snapshot.devices.map(device => ({ device, binding: active.get(device.id) })).filter(({ device, binding }) =>
    (!type || device.device_type === type) && (!state || (state === 'bound' ? !!binding : !binding)) &&
    (!query || [device.device_code, device.name, binding?.user.username ?? ''].some(text => text.toLocaleLowerCase().includes(query))))
}
export async function loadBindingSnapshot(signal: AbortSignal): Promise<BindingSnapshot> {
  const [users, devices, bindings] = await Promise.all([
    allPages<BindingUser>('/api/v1/users', signal), allPages<Device>('/api/v1/devices', signal),
    allPages<DeviceBinding>('/api/v1/device-bindings', signal),
  ])
  return { users, devices, bindings: [...new Map(bindings.map(row => [row.binding_id, row])).values()] }
}
export function saveBinding(change: BindingChange) {
  return api<DeviceBinding>('/api/v1/device-bindings', { method: 'PUT', body: JSON.stringify(change) })
}
export function removeBinding(bindingId: number) {
  return api<DeviceBinding>(`/api/v1/device-bindings/${bindingId}`, { method: 'DELETE' })
}
