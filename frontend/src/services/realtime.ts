import { readonly, ref, watch } from 'vue'
import { session, clearSession } from './auth'
import { applyRealtime, refresh } from './data'
import { RealtimeConnection } from './realtime-connection'
const state = ref('disconnected')
export const realtimeState = readonly(state)
const connection = new RealtimeConnection(
  () => `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/ws/realtime`,
  applyRealtime, () => { void refresh() }, value => { state.value = value }, clearSession,
)
let release: (() => void) | undefined
export function startRealtime() {
  if (release) return
  release = watch(() => session.value?.token, token => { if (token) connection.connect(token); else connection.stop() }, { immediate: true })
}
export function stopRealtime() { release?.(); release = undefined; connection.stop() }
