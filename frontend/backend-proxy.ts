import type { ProxyOptions } from 'vite'

// Server-side setting: supports a separate backend without exposing credentials in URLs.
export function backendProxies(target = 'http://127.0.0.1:8000'): Record<string, ProxyOptions> {
  let origin: URL
  try {
    origin = new URL(target)
    if (!['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password ||
        origin.pathname !== '/' || origin.search || origin.hash || /[\s\x00-\x1f\x7f]/.test(target)) throw new Error()
  } catch {
    throw new Error('RISK_MANAGEMENT_URL 必须是无账号密码、路径和查询参数的 HTTP(S) 服务地址。')
  }
  return {
    '/video': { target: origin.origin, changeOrigin: true },
    '/ws': { target: origin.origin, changeOrigin: true, ws: true },
    '/health': { target: origin.origin, changeOrigin: true },
    '/api': { target: origin.origin, changeOrigin: true },
  }
}
