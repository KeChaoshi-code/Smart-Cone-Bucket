import type { ProxyOptions } from 'vite'
// Server-side only: this module is imported by vite.config.ts, never by src/.
export function amapProxies(securityCode: string): Record<string, ProxyOptions> {
  const configure: ProxyOptions['configure'] = proxy => {
    proxy.on('proxyReq', request => {
      request.removeHeader('authorization'); request.removeHeader('cookie')
      const url = new URL(request.path, 'https://restapi.amap.com')
      url.searchParams.delete('jscode')
      url.searchParams.set('jscode', securityCode)
      request.path = url.pathname + url.search
    })
    // Vite's default proxy logger prints request URLs and error stacks.
    // Keep provider failures useful without logging the server credential.
    proxy.on('error', (error, request) => {
      error.message = '地图服务代理连接失败'; error.stack = '地图服务代理连接失败'
      request.url = '/_AMapService/'
    })
  }
  return {
    '/_AMapService/v4/map/styles': { target: 'https://webapi.amap.com', changeOrigin: true, proxyTimeout: 10000, rewrite: path => path.replace(/^\/_AMapService/, ''), configure },
    '/_AMapService/': { target: 'https://restapi.amap.com', changeOrigin: true, proxyTimeout: 10000, rewrite: path => path.replace(/^\/_AMapService/, ''), configure },
  }
}
