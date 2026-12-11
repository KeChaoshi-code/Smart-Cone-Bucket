<script setup lang="ts">
import { computed, onUnmounted, reactive, ref, watch } from 'vue'
import { ElAlert, ElButton, ElForm, ElFormItem, ElInput, ElMessage, ElOption, ElSelect } from 'element-plus'
import EventLocationPicker from './EventLocationPicker.vue'
import type { Coordinate } from '../map/projection'
import { validCoordinate } from '../map/projection'
import { reverseGeocode } from '../map/amap-sdk'
import { RoadAutofill } from '../services/road-autofill'
import type { RoadAutofillState } from '../services/road-autofill'
import { api } from '../services/api'
import { refresh } from '../services/data'
import { label } from '../services/labels'
import type { RoadEvent } from '../types'
import type { SearchArea } from '../map/search-area'
const props = defineProps<{ event?: RoadEvent; initialArea?: SearchArea }>()
const emit = defineEmits<{ done: []; saving: [value: boolean] }>()
const busy = ref(false); const error = ref('')
watch(busy, value => emit('saving', value), {flush:'sync'})
const form = reactive({ lane: props.event?.lane ?? null as number | null, event_type: props.event?.event_type ?? 'vehicle_breakdown', description: props.event?.description ?? '', severity: props.event?.severity ?? 'medium', longitude: props.event?.location.coordinates[0] as number | undefined, latitude: props.event?.location.coordinates[1] as number | undefined })
const road=reactive<RoadAutofillState>({name:props.event?.road_name??'',status:'idle'})
const autofill=new RoadAutofill(road,reverseGeocode)
const position = computed<Coordinate | undefined>({ get: (): Coordinate | undefined => form.longitude !== undefined && form.latitude !== undefined ? [form.longitude, form.latitude] : undefined, set: (point: Coordinate | undefined) => { form.longitude = point?.[0]; form.latitude = point?.[1] } })
watch(position,point=>{void autofill.select(point)})
onUnmounted(()=>{autofill.cancel();emit('saving',false)})
const roadHint=computed(()=>({idle:'选择现场位置后自动识别道路，也可手动填写。',loading:'正在根据现场位置识别道路…可直接输入道路名称。',road:'已识别附近道路，请核对，可直接修改。',address:'未识别到具体道路，已填入附近地址，可修改。',manual:'已手动填写，将按你的输入保存。',missing:'该位置没有返回道路或地址，请手动填写。',error:'道路自动识别暂不可用，可手动填写或重新识别。'}[road.status]))
async function save() {
  if (busy.value) return
  if (!position.value || !validCoordinate(position.value)) { error.value = '请先在地图上标注事件位置'; return }
  if (road.status==='loading') {error.value='道路识别中，请稍候，或直接手动填写道路名称';return}
  busy.value = true; error.value = ''
  try { const saved=await api<RoadEvent>(props.event ? `/api/v1/events/${props.event.id}` : '/api/v1/events', { method: props.event ? 'PATCH' : 'POST', body: JSON.stringify({...form,road_name:road.name.trim()||null}) }); await refresh(); ElMessage.success(props.event ? '事件已更新' : `事件已创建：${saved.event_code}`); emit('done') }
  catch (e) { error.value = e instanceof Error ? e.message : '事件保存失败' }
  finally { busy.value = false }
}
</script>
<template>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" class="event-editor-alert" />
  <ElForm label-position="top" class="event-editor" :disabled="busy" @submit.prevent="save">
    <EventLocationPicker v-model="position" :event-type="form.event_type" :initial-area="initialArea" :disabled="busy" :inert="busy || undefined" :aria-busy="busy" />
    <div class="event-editor-fields">
      <p class="event-editor-intro"><strong>第 2 步 · 补充事件信息</strong>先搜索道路并在地图上点击标注，也可放大地图精确选点；选好后核对道路信息并保存。</p>
      <ElFormItem label="事件编号"><ElInput :model-value="event?.event_code || '保存时由系统自动生成'" readonly aria-label="系统自动生成的事件编号" /><small class="event-field-hint">编号由系统生成，无需手动填写。</small></ElFormItem>
      <div class="event-editor-pair"><ElFormItem label="事件类型"><ElSelect v-model="form.event_type"><ElOption v-for="kind in ['vehicle_breakdown','traffic_accident','road_maintenance','facility_repair','temporary_construction','other']" :key="kind" :value="kind" :label="label(kind)" /></ElSelect></ElFormItem><ElFormItem label="风险等级"><ElSelect v-model="form.severity"><ElOption v-for="level in ['low','medium','high','critical']" :key="level" :value="level" :label="label(level)" /></ElSelect></ElFormItem></div>
      <ElFormItem label="道路名称"><div class="event-road-field"><ElInput v-model="road.name" placeholder="地图选点后自动识别，也可手动填写" maxlength="200" :disabled="busy" @input="autofill.edit($event)" /><ElButton native-type="button" :disabled="!position || busy" :loading="road.status==='loading'" @click="autofill.select(position)">重新识别</ElButton></div><small class="event-field-hint" role="status">{{ roadHint }}</small></ElFormItem>
      <ElFormItem label="占用车道"><select v-model.number="form.lane" :disabled="busy" aria-label="事件占用车道"><option :value="null">未知 / 未填写</option><option v-for="lane in 8" :key="lane" :value="lane">第 {{ lane }} 车道</option></select><small class="event-field-hint">暂时无法确认时可留空，核实后补充。</small></ElFormItem>
      <ElFormItem label="事件说明"><ElInput v-model="form.description" type="textarea" :rows="4" placeholder="补充现场情况，便于后续处置" maxlength="10000" /></ElFormItem>
    </div>
    <footer class="event-editor-footer"><span>{{ road.status==='loading' ? '正在识别道路，手动填写后也可保存' : position ? '已完成地图标注，可保存事件' : '请在地图上选择现场位置' }}</span><ElButton native-type="submit" type="primary" :disabled="!position || road.status==='loading'" :loading="busy">{{ event ? '保存修改' : '创建道路事件' }}</ElButton></footer>
  </ElForm>
</template>
