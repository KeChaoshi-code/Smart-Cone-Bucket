<script setup lang="ts">
import { computed } from 'vue'
import { eventSymbols } from '../map/event-symbols'
const props = defineProps<{ name: string; size?: number }>()
const paths: Record<string,string[]> = {
  camera: ['M14 4l2 3h5v13H3V7h5l2-3z','M16 13a4 4 0 1 1-8 0 4 4 0 0 1 8 0'],
  expand: ['M8 3H3v5M16 3h5v5M21 16v5h-5M8 21H3v-5'],
  collapse: ['M3 8h5V3M21 8h-5V3M16 21v-5h5M3 16h5v5'],
  play: ['m9 5 11 7-11 7z'],
  stop: ['M6 6h12v12H6z'],
  power: ['M12 2v10','M6 5a9 9 0 1 0 12 0'],
  light: ['M9 18h6M10 22h4','M8 14a6 6 0 1 1 8 0l-1 2H9z'],
  settings: ['M4 7h16M4 17h16','M9 4v6M15 14v6'],
  terminal: ['M3 4h18v16H3z','m6 8 4 4-4 4','M13 16h5'],
  overview: ['M3 3h7v7H3z','M14 3h7v7h-7z','M3 14h7v7H3z','M14 14h7v7h-7z'],
  map: ['m3 5 6-2 6 2 6-2v16l-6 2-6-2-6 2z','M9 3v16M15 5v16'],
  devices: ['m12 3 10 18H2z','M12 9v5','M12 17h.01'],
  events: ['M5 3h14v18H5z','M9 7h6M9 11h6M9 15h3'],
  tasks: ['M4 6h8M4 12h6M4 18h5','m13 14 3 3 5-7'],
  cones: ['m7 3 5 16H2z','M1 21h12M4 13h6','m17 7 4 12h-8z','M12 21h10M15 14h4'],
  users: ['M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2','M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0','M22 21v-2a4 4 0 0 0-3-3.87','M16 3.13a4 4 0 0 1 0 7.75'],
  refresh: ['M20 8a8 8 0 0 0-14-3L3 8','M3 3v5h5','M4 16a8 8 0 0 0 14 3l3-3','M21 21v-5h-5'],
  logout: ['M9 21H4V3h5','M9 12h12','m17 8 4 4-4 4'],
  shield: ['m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6z','m8 12 3 3 5-6'],
  arrow: ['M4 12h16','m14 6 6 6-6 6'],
  location: ['M20 10c0 6-8 11-8 11S4 16 4 10a8 8 0 1 1 16 0','M15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0'],
  target: ['M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0','M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0'],
  actual: ['M5 5l14 14M19 5 5 19','M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0'],
  parked: ['M6 21V3h12l-2 4 2 4H6','M3 21h6'],
  check: ['m5 12 4 4L19 6'],
  alarm: ['M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9','M10 21h4'],
  history: ['M3 12a9 9 0 1 0 3-7','M3 3v5h5','M12 7v5l3 2'],
}
const shape = computed(() => paths[props.name] ?? eventSymbols.find(symbol => symbol.type === props.name)?.paths ?? paths.overview)
</script>
<template><svg class="ui-icon" :width="size || 22" :height="size || 22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path v-for="(path,index) in shape" :key="index" :d="path" /></svg></template>
