<script setup lang="ts">
import { ElAlert } from 'element-plus'
import { data } from '../services/data'
import { permissionDenied } from '../router'
import { realtimeState } from '../services/realtime'
</script>
<template>
  <ElAlert v-if="['reconnecting','disconnected','blocked'].includes(realtimeState)" title="实时通道暂不可用" description="当前保留最近读取的数据；可以点击刷新读取快照，连接恢复后将同步最新状态。" type="warning" :closable="false" show-icon />
  <ElAlert v-if="permissionDenied" title="无权访问该页面" description="当前账号没有此功能权限，已返回工作台；如需访问，请联系管理员。" type="warning" :closable="false" show-icon />
  <p v-if="data.loading && !data.updatedAt" class="muted" role="status">正在加载业务数据…</p>
  <ElAlert v-if="data.error" :title="data.error" description="当前数据可能不是最新状态，请刷新重试。" type="error" :closable="false" show-icon />
  <ElAlert v-if="data.statusErrors" :title="`${data.statusErrors} 台设备状态未能更新`" description="已有数据保留上次状态，统计可能不完整或过期，请刷新重试。" type="warning" :closable="false" show-icon />
</template>
