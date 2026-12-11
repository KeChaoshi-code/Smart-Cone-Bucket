import test from 'node:test'
import assert from 'node:assert/strict'
import { bindingChange, canBind, loadBindingSnapshot, matchingDevices, removeBinding, replacedBindings, saveBinding } from '../src/services/device-bindings.ts'
import { historyLabels } from '../src/services/history.ts'

const devices = [
  { id: 3, device_code: 'EIE-001', name: '重庆三角牌', device_type: 'triangle', enabled: true },
  { id: 4, device_code: 'Master-legacy', name: '主锥桶', device_type: 'master_cone', enabled: true },
  { id: 5, device_code: 'EIE-003', name: '从锥桶', device_type: 'slave_cone', enabled: true },
  { id: 6, device_code: 'EIE-004', name: '停用设备', device_type: 'triangle', enabled: false },
]
const bindings = [
  { binding_id: 10, user: { id: 15, username: 'app-first' }, device: devices[0], binding_status: 'active' },
  { binding_id: 11, user: { id: 16, username: 'app-second' }, device: devices[1], binding_status: 'active' },
  { binding_id: 9, user: { id: 15, username: 'app-first' }, device: devices[1], binding_status: 'inactive' },
]
test('device matching includes unbound and legacy devices, searching both hardware and users', () => {
  const snapshot = { devices, bindings, users: [] }
  assert.equal(matchingDevices(snapshot).length, 4)
  assert.deepEqual(matchingDevices(snapshot, ' APP-SECOND ')[0].device, devices[1])
  assert.equal(matchingDevices(snapshot, '重庆')[0].binding.binding_id, 10)
  assert.equal(matchingDevices(snapshot, 'eie-001')[0].device.id, 3)
  assert.equal(matchingDevices(snapshot, '', 'master_cone', 'bound').length, 1)
  assert.equal(matchingDevices(snapshot, '', '', 'unbound').length, 2)
  assert.deepEqual(devices.map(canBind), [true, true, false, false])
})
test('reassignment captures both reviewed preconditions and warns about both displaced relationships', () => {
  assert.deepEqual(bindingChange(bindings, 15, 4), { user_id: 15, device_id: 4, expected_user_binding_id: 10, expected_device_binding_id: 11 })
  assert.deepEqual(replacedBindings(bindings, 15, 4).map(row => row.binding_id), [10, 11])
  assert.deepEqual(replacedBindings(bindings, 15, 3), [])
  assert.deepEqual(bindingChange(bindings, 17, 6), { user_id: 17, device_id: 6, expected_user_binding_id: null, expected_device_binding_id: null })
  for (const id of [undefined, 0, -1, NaN, Infinity, '15', 1.5, 9007199254740992]) assert.throws(() => bindingChange(bindings, id, 3), /选择/)
})
test('management snapshot reads paginated accounts, devices and binding history without dropping unbound devices', async () => {
  const previous = globalThis.fetch
  const calls = []
  globalThis.fetch = async url => {
    calls.push(url)
    const rows = url.startsWith('/api/v1/users?') ? [{ id: 15, username: 'app-first', enabled: true }] : url.startsWith('/api/v1/devices?') ? devices : [...bindings, bindings[0]]
    return new Response(JSON.stringify(rows))
  }
  try {
    const snapshot = await loadBindingSnapshot(new AbortController().signal)
    assert.equal(calls.length, 3); assert.equal(snapshot.bindings.length, 3); assert.equal(snapshot.devices.length, 4)
    assert.ok(calls.every(url => url.includes('limit=200&offset=0')))
  } finally { globalThis.fetch = previous }
})
test('a failed list response cannot become a partial authoritative binding snapshot', async () => {
  const previous = globalThis.fetch
  globalThis.fetch = async url => url.startsWith('/api/v1/device-bindings?')
    ? new Response(JSON.stringify({ error: { message: '绑定列表不可用' } }), { status: 503 }) : new Response('[]')
  try { await assert.rejects(loadBindingSnapshot(new AbortController().signal), /绑定列表不可用/) }
  finally { globalThis.fetch = previous }
})
test('admin reassignment sends one atomic PUT with no passwords or separate unbind request', async () => {
  const previous = globalThis.fetch; const calls = []
  globalThis.fetch = async (url, options) => { calls.push([url, options]); return new Response(JSON.stringify(bindings[0])) }
  try {
    const change = bindingChange(bindings, 15, 4)
    await saveBinding(change)
    assert.equal(calls.length, 1); assert.equal(calls[0][0], '/api/v1/device-bindings'); assert.equal(calls[0][1].method, 'PUT')
    assert.deepEqual(JSON.parse(calls[0][1].body), change)
    await removeBinding(10)
    assert.equal(calls[1][0], '/api/v1/device-bindings/10'); assert.equal(calls[1][1].method, 'DELETE')
  } finally { globalThis.fetch = previous }
})
test('stale binding conflicts stay visible and cannot be retried automatically', async () => {
  const previous = globalThis.fetch; let calls = 0
  globalThis.fetch = async () => { calls++; return new Response(JSON.stringify({ error: { code: 'STALE_BINDING', message: '绑定关系已变化' } }), { status: 409 }) }
  try { await assert.rejects(saveBinding(bindingChange(bindings, 15, 4)), /绑定关系已变化/); assert.equal(calls, 1) }
  finally { globalThis.fetch = previous }
})
test('binding management is admin-only and audit route is now named 日志', async () => {
  const auth = await import('../src/services/auth.ts'); const router = await import('../src/router.ts')
  const { nextTick } = await import('../node_modules/vue/index.js')
  const previous = globalThis.fetch; globalThis.fetch = async () => new Response('[]')
  try {
    for (const role of ['viewer', 'operator']) {
      auth.setSession('fixture-' + role, 3600, { id: 1, username: role, role }); await nextTick()
      router.navigate('/device-bindings'); assert.equal(router.route.value, '/dashboard'); assert.equal(router.permissionDenied.value, true)
    }
    auth.setSession('fixture-admin', 3600, { id: 2, username: 'admin', role: 'admin' }); await nextTick()
    router.navigate('/device-bindings'); assert.equal(router.route.value, '/device-bindings')
    router.navigate('/operation-logs'); assert.equal(router.routes['/operation-logs'], '日志'); assert.match(document.title, /^日志/)
    assert.equal(historyLabels.binding_assigned, '管理员设置绑定'); assert.equal(historyLabels.unbound, '解除设备绑定')
  } finally { auth.clearSession(); await nextTick(); globalThis.fetch = previous }
})
