<script setup lang="ts">
import { ref } from 'vue'
import { ElDialog } from 'element-plus'
import UiIcon from './UiIcon.vue'

const props = defineProps<{ title: string; subtitle?: string; returnLabel?: string; hint?: string; disabled?: boolean }>()
const expanded = ref(false)
const portal = ref<HTMLElement>()

function open() {
  if (expanded.value || props.disabled) return
  expanded.value = true
}
function close() { expanded.value = false }
defineExpose({ open, close, expanded })
</script>
<template>
  <!-- Move the same map and controls; zoom, search and the draft survive resizing. -->
  <ElDialog v-model="expanded" :title="title" fullscreen append-to-body :show-close="false" :close-on-click-modal="false" class="map-workspace-modal"><div ref="portal" class="map-workspace-portal" /></ElDialog>
  <Teleport :to="portal || 'body'" :disabled="!expanded || !portal">
    <section class="map-workspace" :class="{'is-expanded':expanded}" :aria-label="title">
      <header class="map-workspace-heading">
        <div><p v-if="subtitle">{{ subtitle }}</p><h3>{{ title }}</h3></div>
        <div class="map-workspace-actions"><slot name="actions" /><button type="button" :aria-expanded="expanded" :disabled="!expanded && disabled" @click="expanded ? close() : open()"><UiIcon :name="expanded ? 'collapse' : 'expand'" :size="17" />{{ expanded ? '收起地图' : '放大地图' }}</button></div>
      </header>
      <div class="map-workspace-body"><slot /></div>
      <footer v-if="expanded" class="map-workspace-footer"><span>{{ hint || '可拖动、缩放地图，查看位置和周边道路。' }} <small>Esc 收起地图</small></span><button type="button" @click="close">{{ returnLabel || '返回' }}</button></footer>
    </section>
  </Teleport>
</template>
<style scoped>
.map-workspace { min-width:0; outline:none; }
.map-workspace-heading { display:flex; align-items:center; justify-content:space-between; gap:16px; padding:16px 18px; background:#faf7fc; border-bottom:1px solid #e8dcec; border-radius:14px 14px 0 0; }
.map-workspace-heading h3 { margin:0; font-size:17px; color:#5f3974; }.map-workspace-heading p { margin:0 0 4px; color:#8b7499; font-size:12px; }
.map-workspace-actions { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
.map-workspace-actions button,.map-workspace-footer button { display:inline-flex; align-items:center; justify-content:center; gap:7px; min-height:36px; padding:7px 12px; background:white; border:1px solid #ddcde7; border-radius:8px; color:#682785; font:inherit; font-size:13px; cursor:pointer; white-space:nowrap; }
.map-workspace-actions button:hover { background:#f1e9f6; }.map-workspace-actions button:disabled { opacity:.5; cursor:not-allowed; }
.map-workspace.is-expanded { position:absolute; inset:12px; display:flex; flex-direction:column; background:#fff; border:1px solid #dfd1e8; border-radius:14px; overflow:hidden; }
.is-expanded .map-workspace-heading,.map-workspace-footer { flex-shrink:0; }
.is-expanded .map-workspace-body { flex:1; min-height:0; display:flex; flex-direction:column; overflow:auto; }
.is-expanded .map-workspace-body :deep(.map-search),.is-expanded .map-workspace-body :deep(.location-picker-tip),.is-expanded .map-workspace-body :deep(.location-selection) { flex-shrink:0; }
.is-expanded .map-workspace-body :deep(.risk-map) { height:100%; min-height:0; flex:1; border-radius:0; }
.is-expanded .map-workspace-body :deep(.location-picker-map),.is-expanded .map-workspace-body :deep(.scene-map-canvas) { display:flex; flex:1; min-height:180px; border:0; border-radius:0; }
.is-expanded .map-workspace-body :deep(.location-picker-tip),.is-expanded .map-workspace-body :deep(.location-selection),.is-expanded .map-workspace-body :deep(.map-summary) { margin:0; padding:10px 18px; }
.map-workspace-footer { display:flex; align-items:center; justify-content:space-between; gap:16px; border-top:1px solid #e8dcec; padding:12px 18px; font-size:13px; color:#7a6689; background:#faf7fc; }
.map-workspace-footer small { margin-left:8px; color:#9c8aa8; }.map-workspace-footer button { background:#682785; color:#fff; border-color:#682785; }
@media(max-width:760px) { .map-workspace.is-expanded { inset:0; border:0; border-radius:0; }.map-workspace-heading { padding:13px 12px; gap:8px; align-items:flex-start; }.map-workspace-heading h3 { font-size:15px; }.map-workspace-actions { justify-content:flex-end; }.map-workspace-actions button { min-height:34px; padding:6px 8px; font-size:12px; }.map-workspace-footer { padding:10px 12px; align-items:flex-start; font-size:12px; }.map-workspace-footer small { display:none; } }
</style>
<style>
.el-dialog.map-workspace-modal { padding:0; margin:0; border-radius:0; height:100dvh; max-height:none; max-width:none; background:#f2edf5; }
.map-workspace-modal > .el-dialog__header { display:none; }
.map-workspace-modal > .el-dialog__body { height:100%; padding:0; }
.map-workspace-portal { position:relative; height:100%; }
</style>
