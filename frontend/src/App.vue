<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, onUnmounted, ref } from 'vue'
import { ElButton } from 'element-plus'
import UiIcon from './components/UiIcon.vue'
import WorkspaceNotices from './components/WorkspaceNotices.vue'
import GettingStarted from './components/GettingStarted.vue'
import { clearSession, session } from './services/auth'
import { data, refresh } from './services/data'
import { label, formatTime } from './services/labels'
import { navigate, route, routes } from './router'
import { detailRoute } from './services/detail-route'
import { workspaceSection } from './services/workspace'
const ResourceDetailView = defineAsyncComponent(() => import('./views/ResourceDetailView.vue'))
const guide = ref<InstanceType<typeof GettingStarted>>()
import { startRealtime, stopRealtime, realtimeState } from './services/realtime'
onMounted(startRealtime)
onUnmounted(stopRealtime)
const realtimeLabels: Record<string,string> = { connected:'实时连接正常',connecting:'正在连接',reconnecting:'正在重连',disconnected:'实时未连接',blocked:'连接被拒绝' }
const pages = {
  '/login':defineAsyncComponent(() => import('./views/LoginView.vue')),
  '/dashboard':defineAsyncComponent(() => import('./views/DashboardView.vue')),
  '/map':defineAsyncComponent(() => import('./views/MapView.vue')),
  '/devices':defineAsyncComponent(() => import('./views/DeviceCenterView.vue')),
  '/events':defineAsyncComponent(() => import('./views/EventsView.vue')),
  '/triangle-tasks':defineAsyncComponent(() => import('./views/TriangleTasksView.vue')),
  '/cone-operations':defineAsyncComponent(() => import('./views/ConeOperationsView.vue')),
  '/alarms':defineAsyncComponent(() => import('./views/AlarmsView.vue')),
  '/operation-logs':defineAsyncComponent(() => import('./views/OperationLogsView.vue')),
  '/users':defineAsyncComponent(() => import('./views/UsersView.vue')),
  '/gateway-console':defineAsyncComponent(() => import('./views/DebugCenterView.vue')),
}
const detail = computed(() => detailRoute(route.value))
const section = computed(() => workspaceSection(detail.value?.section || route.value))
const page = computed(() => detail.value && !['/cone-operations','/triangle-tasks'].includes(detail.value.section) ? ResourceDetailView : pages[section.value as keyof typeof pages])
const menu = computed(() => [
  {path:'/dashboard',icon:'overview',text:'运行总览'},
  {path:'/map',icon:'map',text:'风险地图'},
  {path:'/devices',icon:'devices',text:'设备中心'},
  {path:'/events',icon:'events',text:'道路事件'},
  {path:'/triangle-tasks',icon:'tasks',text:'三角牌任务'},
  {path:'/cone-operations',icon:'cones',text:'协同锥桶作业'},
  {path:'/alarms',icon:'alarm',text:'告警中心'},
  ...(session.value?.user.role === 'admin' ? [{path:'/operation-logs',icon:'history',text:'日志'}] : []),
  ...(session.value?.user.role === 'admin' ? [{path:'/users',icon:'users',text:'用户管理'}] : []),
  ...(session.value?.user.role === 'admin' ? [{path:'/gateway-console',icon:'terminal',text:'联调中心'}] : []),
])
</script>
<template>
  <component :is="page" v-if="route === '/login'" />
  <div v-else-if="session" class="workspace" :class="{'command-mode':route === '/dashboard'}">
    <aside class="sidebar"><a href="/dashboard" class="brand-lockup" @click.prevent="navigate('/dashboard')"><span class="brand-symbol"><UiIcon name="devices" :size="29" /></span><span>智警领航<small>道路风险管理平台</small></span></a><p class="nav-caption">工作空间</p>
      <nav aria-label="主导航"><a v-for="item in menu" :key="item.path" :href="item.path" :class="{active:section === item.path}" :aria-current="section === item.path ? 'page' : undefined" @click.prevent="navigate(item.path)"><UiIcon :name="item.icon" /><span>{{ item.text }}</span></a></nav>
      <div class="sidebar-footer"><UiIcon name="shield" :size="20" /><div>云端协同，现场执行<small>让每一次处置有迹可循</small></div></div>
    </aside>
    <div class="main-area"><header class="topbar"><a v-if="route === '/dashboard'" class="command-brand" href="/dashboard" @click.prevent="navigate('/dashboard')"><UiIcon name="shield" :size="28" /><span>智警领航<small>道路风险态势感知平台</small></span></a><div v-else class="breadcrumb"><span>工作台</span><span class="breadcrumb-separator">/</span><strong>{{ routes[section as keyof typeof routes] || '页面不存在' }}</strong></div>
      <div class="topbar-actions"><span class="connection-status" :class="{'is-connected':realtimeState === 'connected'}"><i></i>{{ realtimeLabels[realtimeState] }}</span><ElButton text aria-label="查看使用流程" @click="guide?.show()">使用流程</ElButton><ElButton aria-label="刷新业务数据" :loading="data.loading" :title="data.updatedAt ? `最近更新 ${formatTime(data.updatedAt)}` : '刷新业务数据'" @click="refresh"><UiIcon name="refresh" :size="18" /><span>刷新</span></ElButton><div class="account"><span class="account-avatar">{{ session.user.username.slice(0,1) }}</span><div class="account-text"><strong>{{ session.user.username }}</strong><small>{{ label(session.user.role) }}</small></div><ElButton text aria-label="退出登录" @click="clearSession"><UiIcon name="logout" :size="18" /><span>退出</span></ElButton></div></div>
    </header>
      <nav v-if="route === '/dashboard'" class="command-nav" aria-label="主导航"><a v-for="item in menu" :key="item.path" :href="item.path" :class="{active:section === item.path}" :aria-current="section === item.path ? 'page' : undefined" @click.prevent="navigate(item.path)"><UiIcon :name="item.icon" :size="18" />{{ item.text }}</a></nav>
      <main class="page-content"><WorkspaceNotices v-if="route !== '/dashboard'" />
        <component :is="page" v-if="page" :key="section" /><section v-else class="panel empty-page"><UiIcon name="location" :size="44" /><h1>页面不存在</h1><p class="muted">从左侧导航选择你要查看的业务页面。</p><ElButton type="primary" @click="navigate('/dashboard')">返回总览</ElButton></section>
      </main><footer class="page-footer"><span>智警领航 · 道路风险管理平台</span><span>{{ data.updatedAt ? `数据更新于 ${formatTime(data.updatedAt)}` : '等待业务数据连接' }}</span></footer>
    </div>
    <GettingStarted ref="guide" />
  </div>
</template>
