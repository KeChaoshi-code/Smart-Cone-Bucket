import { accessToken, clearSession } from './auth'
import { acceptsRecord } from './record-order'
export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) { super(message); this.status = status }
}
export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  if (!path.startsWith('/api/v1/')) throw new Error('接口地址无效')
  const publicAuth = path === '/api/v1/auth/login' || path === '/api/v1/auth/setup'
  const headers = new Headers(options.headers)
  const token = accessToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (options.body) headers.set('Content-Type', 'application/json')
  const controller = new AbortController()
  const relay = () => controller.abort()
  options.signal?.addEventListener('abort', relay, { once: true })
  if (options.signal?.aborted) controller.abort()
  const timeout = setTimeout(() => controller.abort(), 15000)
  try {
    const response = await fetch(path, { ...options, headers, signal: controller.signal, cache: 'no-store' })
    if (!publicAuth && accessToken() !== token) throw new ApiError(409, '会话已变化，请重新请求')
    if (response.status === 401 && !publicAuth) clearSession()
    if (!response.ok) {
      let message = `请求失败（${response.status}）`
      try { const data = await response.json(); if (typeof data.error?.message === 'string') message = data.error.message } catch { /* Non-JSON proxy errors. */ }
      throw new ApiError(response.status, message)
    }
    if (response.status === 204) return undefined as T
    const result = await response.json() as T
    if (!publicAuth && accessToken() !== token) throw new ApiError(409, '会话已变化，请重新请求')
    return result
  } catch (error) {
    if (error instanceof ApiError) throw error
    if (options.signal?.aborted) throw error
    throw new Error('服务连接失败或请求超时，请检查后端连接')
  } finally {
    clearTimeout(timeout)
    options.signal?.removeEventListener('abort', relay)
  }
}
export async function allPages<T>(path: string, signal: AbortSignal): Promise<T[]> {
  const rows: T[] = []
  const seen = new Map<number, number>()
  for (let offset = 0; offset <= 100000; offset += 200) {
    const page = await api<T[]>(`${path}${path.includes('?') ? '&' : '?'}limit=200&offset=${offset}`, { signal })
    if (!Array.isArray(page)) throw new Error('列表响应格式无效')
    for (const item of page) {
      const record = item as { id?: number; revision?: number; updated_at?: string } | null
      if (!record || !Number.isSafeInteger(record.id)) { rows.push(item); continue }
      const index = seen.get(record.id!)
      if (index === undefined) { seen.set(record.id!, rows.length); rows.push(item) }
      else if (acceptsRecord(rows[index] as { revision?: number; updated_at?: string }, record)) rows[index] = item
    }
    if (page.length < 200) return rows
  }
  throw new Error('数据超过当前分页范围，请缩小数据范围后再试')
}
