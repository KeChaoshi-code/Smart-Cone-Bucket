<script setup lang="ts">
import UiIcon from './UiIcon.vue'
import { eventSymbols } from '../map/event-symbols'
</script>
<template><span v-for="symbol in eventSymbols" :key="symbol.type" class="event-legend-item"><b class="event-legend-symbol" :style="{backgroundColor:symbol.color}"><UiIcon :name="symbol.type" :size="18" /></b>{{ symbol.label }}</span></template>
<style scoped>
.event-legend-item{display:inline-flex;align-items:center;gap:7px;white-space:nowrap}.event-legend-symbol{display:grid;place-items:center;width:25px;height:25px;flex-shrink:0;color:#fff;border-radius:50%;border:1px solid #ffffffb3;box-shadow:0 1px 4px #28394b20}
</style>
