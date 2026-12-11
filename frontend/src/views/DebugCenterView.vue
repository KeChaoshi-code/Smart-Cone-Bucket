<script setup lang="ts">
import { computed } from 'vue'
import GatewayConsoleView from './GatewayConsoleView.vue'
import PortDebugView from './PortDebugView.vue'
import { navigate, route, routeQuery } from '../router'
const messages = computed(() => route.value === '/port-debug')
function target(path: string) { const device = routeQuery.value.get('device'); return path + (device ? `?device=${encodeURIComponent(device)}` : '') }
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">App · 云端 · 设备</p><h1>联调中心</h1><p class="muted">在设备控制与消息链路之间切换，核对每次下发、处理及真实回执。</p></div></section>
  <nav class="center-tabs" aria-label="联调中心功能"><a :href="target('/gateway-console')" :class="{active:!messages}" :aria-current="!messages ? 'page' : undefined" @click.prevent="navigate(target('/gateway-console'))">设备控制</a><a :href="target('/port-debug')" :class="{active:messages}" :aria-current="messages ? 'page' : undefined" @click.prevent="navigate(target('/port-debug'))">消息链路 / 端口调试</a></nav>
  <PortDebugView v-if="messages" embedded /><GatewayConsoleView v-else embedded />
</template>
