<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { ElAlert, ElButton } from 'element-plus'
import { api } from '../services/api'
import { evidenceBlob } from '../services/evidence'
import { formatTime } from '../services/labels'
const props = defineProps<{eventId: number}>()
interface Evidence {record_id:number; device_code:string; received_at:string; sha256:string}
const items = ref<Evidence[]>([]), total = ref(0), error = ref(''), loading = ref(false)
const image = ref(''), selected = ref<number>(), imageError = ref(''), imageLoading = ref(false)
let request: AbortController | undefined, imageRequest: AbortController | undefined
function clearImage() {
  imageRequest?.abort(); imageLoading.value = false; selected.value = undefined; imageError.value = ''
  if (image.value) URL.revokeObjectURL(image.value)
  image.value = ''
}
async function load() {
  request?.abort(); const controller = new AbortController(); request = controller
  const target = props.eventId
  loading.value = true; error.value = ''
  try {
    const result = await api<{items:Evidence[]; total:number}>(`/api/v1/events/${target}/evidence`, {signal:controller.signal})
    if (!controller.signal.aborted && target === props.eventId) {items.value = result.items; total.value = result.total}
  } catch (exception) { if (!controller.signal.aborted) error.value = exception instanceof Error ? exception.message : '证据读取失败' }
  finally { if (request === controller) loading.value = false }
}
async function open(recordId: number) {
  clearImage(); selected.value = recordId; imageLoading.value = true
  const controller = new AbortController(); imageRequest = controller
  const target = props.eventId
  try {
    const blob = await evidenceBlob(target, recordId, controller.signal)
    if (!controller.signal.aborted && target === props.eventId) image.value = URL.createObjectURL(blob)
  } catch (exception) { if (!controller.signal.aborted) imageError.value = exception instanceof Error ? exception.message : '图片读取失败' }
  finally { if (imageRequest === controller) imageLoading.value = false }
}
watch(() => props.eventId, () => {clearImage(); items.value = []; total.value = 0; void load()}, {immediate:true})
onUnmounted(() => {request?.abort(); clearImage()})
</script>
<template>
  <section class="event-evidence"><h3>现场图片与来源 <ElButton link :disabled="loading" @click="load">{{ loading ? '正在读取' : '刷新证据' }}</ElButton></h3>
    <ElAlert v-if="error" :title="error" type="error" :closable="false" />
    <p v-if="!items.length && !loading && !error" class="muted">尚无关联图片。请核对现场位置、车道和情况后再确认事件。</p>
    <p v-if="items.length" class="muted">共{{ total }}份关联图片，展示最近{{ items.length }}份。图片来自App上报，云端收到图片不代表已核验现场风险。</p>
    <article v-for="item in items" :key="item.record_id"><p><strong>{{ item.device_code }}</strong> · 云端收到 {{ formatTime(item.received_at) }} <ElButton link @click="open(item.record_id)">查看原图</ElButton></p><details><summary>图片校验值 SHA-256</summary><code>{{ item.sha256 }}</code></details></article>
    <p v-if="imageLoading" role="status">正在读取原图…</p><ElAlert v-if="imageError" :title="imageError" type="error" :closable="false" />
    <div v-if="image"><img :src="image" :alt="`事件现场图片，记录${selected}`"><ElButton link @click="clearImage">收起图片</ElButton></div>
  </section>
</template>
<style scoped>
.event-evidence { margin:20px 0; }.event-evidence article { padding:8px 0; border-bottom:1px solid var(--border-color,#e5e7eb); }.event-evidence img {display:block;max-width:100%;max-height:480px;margin:12px 0;}.event-evidence code {overflow-wrap:anywhere;}
</style>
