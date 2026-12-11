import { ref, watch } from 'vue'
import { detailRoute } from './services/detail-route'
import { session, accessToken } from './services/auth'
import { navigationTarget } from './services/navigation'
export const routes = {
  '/port-debug': '联调中心',
  '/gateway-console': '联调中心',
  '/login': '登录', '/dashboard': '运行总览', '/map': '风险地图', '/devices': '设备中心', '/device-bindings': '设备中心', '/events': '道路事件', '/triangle-tasks': '三角牌任务', '/cone-operations': '协同锥桶作业', '/alarms': '告警中心', '/operation-logs': '日志', '/users': '用户管理',
} as const
export type Route = keyof typeof routes
export const route = ref<string>(location.pathname)
export const routeQuery = ref(new URLSearchParams(location.search || ''))
export const permissionDenied = ref(false)
let returnTo: string = '/dashboard'
function guard(address: string): string {
  const target = navigationTarget(address), path = target.path
  if (!accessToken() && path !== '/login') {
    if (path in routes || detailRoute(path)) returnTo = target.address
    return '/login'
  }
  if (accessToken() && path === '/login') return guard(returnTo)
  if (accessToken() && ['/users', '/operation-logs', '/device-bindings', '/port-debug', '/gateway-console'].includes(path) && session.value?.user.role !== 'admin') { permissionDenied.value = true; return '/dashboard' }
  return target.address
}
export function navigate(path: string, replace = false) {
  permissionDenied.value = false
  const target = guard(path)
  const parsed = navigationTarget(target)
  if (replace) history.replaceState(null, '', target)
  else if (currentAddress() !== target) history.pushState(null, '', target)
  route.value = parsed.path
  if (routeQuery.value.toString() !== parsed.query.toString()) routeQuery.value = parsed.query
  document.title = `${routes[(detailRoute(parsed.path)?.section || parsed.path) as Route] ?? '页面不存在'} · 智警领航`
}
const currentAddress = () => location.pathname + (location.pathname.includes('?') ? '' : location.search || '')
window.addEventListener('popstate', () => navigate(currentAddress(), true))
watch(session, () => navigate(currentAddress(), true))
navigate(currentAddress(), true)
