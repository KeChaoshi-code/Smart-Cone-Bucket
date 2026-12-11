<script setup lang="ts">
import { computed } from 'vue'
import UiIcon from './UiIcon.vue'
import { data } from '../services/data'
import { outcomes,eventEvidenceCsv,sourceBreakdown } from '../services/product-insights'
const props=defineProps<{now:number}>()
const stats=computed(()=>outcomes(data.events,props.now))
const sources=computed(()=>sourceBreakdown(data.events,props.now))
function exportEvidence(){
  if(!data.updatedAt||data.loading||data.error)return
  const url=URL.createObjectURL(new Blob([eventEvidenceCsv(data.events,props.now,data.updatedAt)],{type:'text/csv;charset=utf-8'}))
  const date=new Date(props.now),stamp=[date.getFullYear(),String(date.getMonth()+1).padStart(2,'0'),String(date.getDate()).padStart(2,'0')].join('-')
  const link=document.createElement('a');link.href=url;link.download=`道路事件处置记录-${stamp}.csv`;link.style.display='none';document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000)
}
</script>
<template><section class="board-panel outcome-panel"><header><h2><UiIcon name="check" :size="19" />全平台事件处置记录</h2><button :disabled="!data.updatedAt||data.loading||!!data.error" @click="exportEvidence">导出记录 ↗</button></header><p class="outcome-scope">近30天新建事件 · 排除作废记录</p><div class="sidebar-metrics"><article><span>事件样本</span><strong>{{ data.updatedAt?stats.total:'—' }}<small>起</small></strong></article><article><span>已关闭</span><strong>{{ data.updatedAt?stats.closed:'—' }}<small>起</small></strong></article></div><div class="outcome-row"><span>关闭比例</span><strong>{{ data.updatedAt&&stats.rate!==null?`${(stats.rate*100).toFixed(1)}%`:'暂无样本' }}</strong></div><progress v-if="data.updatedAt&&stats.total" :value="stats.closed" :max="stats.total" aria-label="近30天事件关闭比例"></progress><div class="outcome-row"><span>闭环耗时中位数</span><strong>{{ data.updatedAt&&stats.medianMinutes!==null?`${Math.round(stats.medianMinutes)} 分钟`:'暂无有效样本' }}</strong></div><p v-if="sources.length" class="outcome-scope">上报来源：<span v-for="(item,index) in sources" :key="item.source">{{ index ? ' · ' : '' }}{{ item.source === 'worker' ? '作业人员 / App' : item.source === 'manual' ? '人工登记' : item.source }} {{ item.count }}</span></p><small class="outcome-note">创建至关闭 · {{ stats.durationSamples }} 个有效耗时样本；导出含明细，可核对处置记录。测试/演示记录未单独排除。</small></section></template>
