import test from 'node:test'
import assert from 'node:assert/strict'
import { clientLabel, formatPreview, mergeMessages } from '../src/services/port-debug.ts'
import { nextTick } from 'vue'
import { setSession, clearSession } from '../src/services/auth.ts'
import { navigate, route } from '../src/router.ts'
import { setupFixture } from './sfc-fixture.mjs'

const settle = () => new Promise(resolve => setImmediate(resolve))
const state = () => ({buffer_id: 'first-buffer', running: false, host: '0.0.0.0', port: 8082, protocol: 'http', capacity: 500, retained: 0, total: 0, evicted: 0, preview_bytes: 8192, http_body_limit: 65536, clients: 0})

test('source labels and JSON previews handle empty, truncated and binary text', () => {
  assert.equal(clientLabel({client_kind: 'app'}), 'App')
  assert.equal(clientLabel({client_kind: 'device'}), '设备')
  assert.equal(clientLabel({}), '未知来源')
  assert.equal(formatPreview('{"lane":2}'), '{\n  "lane": 2\n}')
  assert.equal(formatPreview('{"truncated'), '{"truncated')
  assert.equal(formatPreview('ff 00'), 'ff 00')
  assert.equal(formatPreview(''), '（空消息体）')
})

test('message detail stays pinned while polling replaces, evicts and clears the buffer', async () => {
  const server = {...state(), capacity: 1}
  let messages = [{id: 1, port: 8082, content: '{"old":true}', query: {deviceId: 'CONE-1'}}]
  const f = await setupFixture('../src/views/PortDebugView.vue', {}, {}, {
    api: () => ({state: {...server}, messages, cursor: messages.at(-1)?.id ?? 0, missed: 0}),
  })
  try {
    await settle()
    f.vm.openDetail(f.vm.rows.value[0])
    f.vm.rows.value[0].query.deviceId = 'changed'
    messages = [{id: 2, port: 8082, content: 'new'}]
    await f.vm.load()
    assert.equal(f.vm.rows.value[0].id, 2)
    server.buffer_id = 'cleared-buffer'; messages = []
    await f.vm.load()
    assert.equal(f.vm.rows.value.length, 0)
    assert.equal(f.vm.detailOpen.value, true)
    assert.equal(f.vm.selected.value.id, 1)
    assert.equal(f.vm.selected.value.query.deviceId, 'CONE-1')
    f.vm.changeSource()
    assert.equal(f.vm.detailOpen.value, false)
  } finally { f.cleanup() }
})

test('source filter combines with port, device and App session search', async () => {
  const messages = [
    {id: 1, port: 8082, client_kind: 'device', device_code: 'CONE-1'},
    {id: 2, port: 8082, client_kind: 'app', username: 'alice', device_code: 'CONE-1', app_session_ref: 'session-one'},
    {id: 3, port: 8000, client_kind: 'web', username: 'admin'},
  ]
  const f = await setupFixture('../src/views/PortDebugView.vue', {}, {}, {
    api: () => ({state: state(), messages, cursor: 3, missed: 0}),
  })
  try {
    await settle()
    assert.deepEqual(f.vm.visible.value.map(row => row.id), [2, 1])
    f.vm.clientFilter.value = 'app'; f.vm.filter.value = 'session-one'
    assert.deepEqual(f.vm.visible.value.map(row => row.id), [2])
    f.vm.filter.value = 'CONE-2'
    assert.equal(f.vm.visible.value.length, 0)
    f.vm.filter.value = ''; f.vm.observedPort.value = ''; f.vm.clientFilter.value = 'web'
    assert.deepEqual(f.vm.visible.value.map(row => row.id), [3])
  } finally { f.cleanup() }
})

test('shared device context keeps App login and device list visible until filtering is explicit', async () => {
  const messages = [
    {id: 1, port: 8082, client_kind: 'app', path: '/api/v1/auth/login', status: 200},
    {id: 2, port: 8082, client_kind: 'app', path: '/api/v1/devices', status: 200},
    {id: 3, port: 8082, client_kind: 'device', device_code: 'CONE-1'},
  ]
  const f = await setupFixture('../src/views/PortDebugView.vue', {}, {}, {
    api: () => ({state: state(), messages, cursor: 3, missed: 0}),
  })
  try {
    await settle()
    f.io.routeQuery.value = new URLSearchParams('device=CONE-1'); await nextTick()
    assert.equal(f.vm.contextDevice.value, 'CONE-1')
    assert.equal(f.vm.filter.value, '')
    assert.equal(f.vm.hasFilters.value, false)
    assert.deepEqual(f.vm.visible.value.map(row => row.id), [3, 2, 1])
    f.io.routeQuery.value = new URLSearchParams('device=CONE-1&scope=device'); await nextTick()
    assert.equal(f.vm.deviceOnly.value, true)
    assert.equal(f.vm.portRows.value.length, 3)
    assert.deepEqual(f.vm.visible.value.map(row => row.id), [3])
    f.vm.clientFilter.value = 'app'
    assert.equal(f.vm.visible.value.length, 0)
    assert.equal(f.vm.hasFilters.value, true)
    f.vm.clearFilters()
    assert.equal(f.vm.observedPort.value, '8082')
    assert.equal(f.vm.hasFilters.value, false)
    assert.deepEqual(f.vm.visible.value.map(row => row.id), [3, 2, 1])
    f.io.routeQuery.value = new URLSearchParams('device=CONE-2'); await nextTick()
    assert.equal(f.vm.deviceOnly.value, false)
    assert.equal(f.vm.visible.value.length, 3)
  } finally { f.cleanup() }
})

test('debug message batches deduplicate, preserve chronological order and bound memory', () => {
  const initial = [{id: 2, content: 'old'}, {id: 1}]
  const result = mergeMessages(initial, [{id: 2, content: 'updated'}, {id: 3}, {id: 4}], 3)
  assert.deepEqual(result.map(row => row.id), [2, 3, 4])
  assert.equal(result[0].content, 'updated')
  assert.equal(initial[0].content, 'old')
})
test('port debugger route is available only to admin', async () => {
  for (const role of ['operator', 'viewer', 'admin']) {
    setSession('debug-fixture', 3600, {id: 1, username: 'fixture', role})
    await nextTick()
    navigate('/port-debug')
    assert.equal(route.value, role === 'admin' ? '/port-debug' : '/dashboard')
  }
  clearSession()
  await nextTick()
})

test('automatic refresh preserves unsaved listener configuration', async () => {
  const server = state()
  const f = await setupFixture('../src/views/PortDebugView.vue', {}, {}, {
    api: path => path.endsWith('/start') ? {...server, running: true} : {state: {...server}, messages: [], cursor: 0, missed: 0},
  })
  try {
    await settle()
    f.vm.source.value = 'receiver'
    f.vm.port.value = 8083; f.vm.protocol.value = 'udp'; f.vm.host.value = '127.0.0.1'
    await f.vm.load()
    assert.equal(f.vm.port.value, 8083)
    assert.equal(f.vm.protocol.value, 'udp')
    await f.vm.control('start')
    const [, options] = f.io.requests.find(([path]) => path.endsWith('/start'))
    assert.deepEqual(JSON.parse(options.body), {port: 8083, protocol: 'udp', host: '127.0.0.1'})
  } finally { f.cleanup() }
})

test('resuming refresh clears stale messages after another admin clears the server buffer', async () => {
  const server = state()
  let messages = [{id: 1, content: 'old'}]
  const f = await setupFixture('../src/views/PortDebugView.vue', {}, {}, {
    api: path => path.startsWith('/api/v1/port-debug?') ? {...server} : {state: {...server}, messages: [...messages], cursor: messages.at(-1)?.id ?? 0, missed: 0},
  })
  try {
    await settle()
    assert.equal(f.vm.rows.value[0].content, 'old')
    f.vm.paused.value = true
    server.buffer_id = 'cleared-buffer'; messages = [{id: 2, content: 'new'}]
    await f.vm.load()
    assert.equal(f.vm.rows.value[0].content, 'old')
    f.vm.paused.value = false
    await f.vm.load()
    assert.deepEqual(f.vm.rows.value.map(row => row.content), ['new'])
    assert.match(f.io.requests.at(-1)[0], /buffer_id=first-buffer/)
  } finally { f.cleanup() }
})

test('leaving the debug page aborts pending polling and ignores delayed messages', async () => {
  let release
  const response = new Promise(resolve => {release = resolve})
  const f = await setupFixture('../src/views/PortDebugView.vue', {}, {}, {api: () => response})
  try {
    const signal = f.io.requests[0][1].signal
    f.unmount()
    assert.equal(signal.aborted, true)
    release({state: state(), messages: [{id: 1, content: 'late'}], cursor: 1, missed: 0})
    await settle()
    assert.equal(f.vm.rows.value.length, 0)
  } finally { f.cleanup() }
})
