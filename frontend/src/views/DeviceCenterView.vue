<script setup lang="ts">
import { computed } from 'vue'
import DevicesView from './DevicesView.vue'
import DeviceBindingsView from './DeviceBindingsView.vue'
import { session } from '../services/auth'
import { navigate, route } from '../router'
const bindings = computed(() => route.value === '/device-bindings' && session.value?.user.role === 'admin')
</script>
<template>
  <section class="page-heading"><div><p class="eyebrow">设施与归属</p><h1>设备中心</h1><p class="muted">登记现场设备、查看接入状态，并在同一板块管理 App 用户归属。</p></div></section>
  <nav class="center-tabs" aria-label="设备中心功能"><a href="/devices" :class="{active:!bindings}" :aria-current="!bindings ? 'page' : undefined" @click.prevent="navigate('/devices')">设备资料</a><a v-if="session?.user.role === 'admin'" href="/device-bindings" :class="{active:bindings}" :aria-current="bindings ? 'page' : undefined" @click.prevent="navigate('/device-bindings')">用户绑定</a></nav>
  <DeviceBindingsView v-if="bindings" embedded /><DevicesView v-else embedded />
</template>
