import { readonly, ref } from 'vue'
import type { User } from '../types'
interface Session { token: string; expiresAt: number; user: User }
const KEY = 'risk-platform-session'
const state = ref<Session | null>(null)
let expiryTimer: ReturnType<typeof setTimeout> | undefined
export const session = readonly(state)
export function clearSession() {
  clearTimeout(expiryTimer)
  state.value = null
  try { sessionStorage.removeItem(KEY) } catch { /* Session still clears in memory. */ }
}
function valid(value: unknown): value is Session {
  if (!value || typeof value !== 'object') return false
  const s = value as Session
  return typeof s.token === 'string' && !!s.token && typeof s.expiresAt === 'number' && Number.isFinite(s.expiresAt) && s.expiresAt > Date.now()
    && !!s.user && Number.isSafeInteger(s.user.id) && typeof s.user.username === 'string'
    && ['admin', 'operator', 'viewer'].includes(s.user.role)
}
export function setSession(token: string, expiresIn: number, user: User) {
  if (!Number.isFinite(expiresIn) || expiresIn <= 0 || expiresIn > 86400) throw new Error('登录有效期无效')
  const value = { token, expiresAt: Date.now() + expiresIn * 1000, user }
  if (!valid(value)) throw new Error('登录响应无效')
  state.value = value
  try { sessionStorage.setItem(KEY, JSON.stringify(value)) } catch { /* Memory-only login remains usable. */ }
  clearTimeout(expiryTimer)
  expiryTimer = setTimeout(clearSession, Math.min(expiresIn * 1000, 2147483647))
}
export function accessToken() {
  if (state.value && state.value.expiresAt <= Date.now()) clearSession()
  return state.value?.token ?? null
}
try {
  const restored: unknown = JSON.parse(sessionStorage.getItem(KEY) ?? 'null')
  if (valid(restored)) setSession(restored.token, (restored.expiresAt - Date.now()) / 1000, restored.user)
  else clearSession()
} catch { clearSession() }
