import { readFileSync } from 'node:fs'
import { stripTypeScriptTypes } from 'node:module'
import { parse, compileScript } from '@vue/compiler-sfc'
import { effectScope, reactive, ref } from 'vue'

const vueUrl = new URL('../node_modules/vue/dist/vue.runtime.esm-bundler.js', import.meta.url).href
const key = '__riskSfcFixture'
let serial = 0
// Compile the actual setup with Vue reactivity; isolate external dependencies.
export async function setupFixture(path, props = {}, values = {}, dependencies = {}) {
  let resolve, reject
  const confirmation = new Promise((yes, no) => { resolve = yes; reject = no })
  const operation = { id: 1, revision: 1, name: '作业', event_id: 1, master_device_id: 1, operation_status: 'created', members: [] }
  const io = { confirmations: 0, requests: [], callbacks: [], emitted: [], realtime: [],
    data: reactive({ devices: [], tasks: [], events: [], operations: [operation], alarms: [{ id: 1, revision: 1 }], statuses: new Map(), ...values }),
    session: ref({ user: { id: 1, username: 'fixture', role: 'admin' } }),
    route: ref('/fixture'), routeQuery: ref(new URLSearchParams()),
    confirm() { io.confirmations++; return confirmation },
    api(...args) { io.requests.push(args); return dependencies.api ? dependencies.api(...args) : { device_token: 'new-fixture-token' } },
  }
  globalThis[key] = io
  const suffix = `\n// fixture ${++serial}`
  const url = source => `data:text/javascript,${encodeURIComponent(source + suffix)}`
  const { descriptor } = parse(readFileSync(new URL(path, import.meta.url), 'utf8'))
  const compiled = compileScript(descriptor, { id: `fixture-${serial}` })
  let source = compiled.content
  const groups = new Map()
  for (const entry of Object.values(compiled.imports)) {
    if (entry.isType) continue
    if (!groups.has(entry.source)) groups.set(entry.source, new Set())
    groups.get(entry.source).add(entry.imported)
  }
  for (const [name, imports] of groups) {
    let mock
    if (name === 'vue') mock = `export * from ${JSON.stringify(vueUrl)};
      export function onUnmounted(fn) { globalThis.${key}.callbacks.push(fn) }
      export function onMounted() {}`
    else if (name === 'element-plus') mock = [...imports].map(item => {
      if (item === 'ElMessageBox') return `export const ElMessageBox={confirm(...args){return globalThis.${key}.confirm(...args)},prompt(...args){return globalThis.${key}.confirm(...args)}};`
      if (item === 'ElMessage') return 'export const ElMessage={success(){},error(){}};'
      return `export const ${item}={};`
    }).join('\n')
    else if (name.endsWith('/api')) mock = `export async function api(...args){return globalThis.${key}.api(...args)}; export async function allPages(...args){return globalThis.${key}.api(...args)}`
    else if (name.endsWith('/data')) mock = `export const data=globalThis.${key}.data; export async function refresh(){}; export function applyRealtime(value){globalThis.${key}.realtime.push(value)}`
    else if (name.endsWith('/auth')) mock = `export const session=globalThis.${key}.session;`
    else if (name.endsWith('/port-debug')) mock = `export * from ${JSON.stringify(new URL('../src/services/port-debug.ts', import.meta.url).href)};`
    else if (name.endsWith('/gateway')) mock = `export * from ${JSON.stringify(new URL('../src/services/gateway.ts', import.meta.url).href)};`
    else if (name.endsWith('/evidence')) mock = `export * from ${JSON.stringify(new URL('../src/services/evidence.ts', import.meta.url).href)};`
    else if (name.endsWith('/users')) mock = `export * from ${JSON.stringify(new URL('../src/services/users.ts', import.meta.url).href)};`
    else if (name.endsWith('/router')) mock = `export const route=globalThis.${key}.route, routeQuery=globalThis.${key}.routeQuery; export function navigate(){}`
    else mock = [...imports].map(item => item === 'default' ? 'export default {};' : `export const ${item}=(...args)=>undefined;`).join('\n')
    source = source.replaceAll(`from '${name}'`, `from ${JSON.stringify(url(mock))}`)
  }
  const { default: component } = await import(url(stripTypeScriptTypes(source)))
  const scope = effectScope()
  const vm = scope.run(() => component.setup(props, { emit(...args) { io.emitted.push(args) }, expose() {} }))
  function unmount() {
    scope.stop()
    for (const callback of io.callbacks.splice(0)) callback()
  }
  function cleanup() { unmount(); delete globalThis[key] }
  return { vm, io, resolve, reject, unmount, cleanup, operation }
}
