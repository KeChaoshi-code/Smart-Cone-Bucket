<script setup lang="ts">
import { computed } from 'vue'
import { ElButton } from 'element-plus'
import { route, navigate } from '../router'
import { detailRoute } from '../services/detail-route'
import DeviceDetail from '../components/DeviceDetail.vue'
import EventDetail from '../components/EventDetail.vue'
const detail=computed(()=>detailRoute(route.value))
</script>
<template><template v-if="detail"><section class="page-heading"><div><p class="eyebrow">现场信息与处置记录</p><h1>{{ detail.section==='/devices'?'设备详情':'道路事件详情' }}</h1></div><ElButton @click="navigate(detail!.section)">返回列表</ElButton></section><DeviceDetail v-if="detail.section==='/devices'" :key="detail.id" :id="detail.id" /><section v-else class="panel"><EventDetail :key="detail.id" :id="detail.id" /></section></template></template>
