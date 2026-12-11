import type { AccountType, Role } from '../types'
export const PASSWORD_MIN_LENGTH = 5
export const accountTypeLabels: Record<AccountType, string> = { app: 'App 用户', web: '云平台用户', both: '兼容账号（双端）' }
export function accountCreateBody(form: { username: string; password: string; confirm_password: string; role: Role; account_type: 'app' | 'web' }) {
  return { username: form.username.trim(), password: form.password, confirm_password: form.confirm_password,
    account_type: form.account_type, role: form.account_type === 'app' ? 'viewer' : form.role }
}
export interface SetupStatus { initialization_required: boolean; setup_available: boolean; password_min_length: number; csrf_token?: string }
export function accountValidation(username: string, password: string, confirmation: string): string {
  const name = username.trim()
  if ([...name].length < 1 || [...name].length > 64 || !/^[\p{L}\p{N}_.-]+$/u.test(name)) return '用户名需为 1–64 个字符，可用中文、字母、数字、点、下划线和连字符'
  if ([...password].length < PASSWORD_MIN_LENGTH) return `密码至少 ${PASSWORD_MIN_LENGTH} 个字符`
  if ([...password].length > 1024) return '密码不能超过 1024 个字符'
  if (password !== confirmation) return '两次输入的密码不一致'
  return ''
}
