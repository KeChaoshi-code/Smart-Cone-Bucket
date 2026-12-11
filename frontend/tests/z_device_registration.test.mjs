import test from 'node:test'
import assert from 'node:assert/strict'
import { setupFixture } from './sfc-fixture.mjs'

const device = { id: 42, device_code: 'CONE-M-NEW', name: '新主车', device_type: 'master_cone', enabled: true, created_at: '2026-10-18T00:00:00Z', updated_at: '2026-10-18T00:00:00Z' }

test('console registration posts one device, updates local data and returns the created device', async () => {
  let finish
  const pending = new Promise(resolve => { finish = resolve })
  const f = await setupFixture('../src/components/DeviceRegistration.vue', { gateway: true }, {}, { api: () => pending })
  try {
    f.vm.form.value.device_code = ' CONE-M-NEW '; f.vm.form.value.name = ' 新主车 '
    const first = f.vm.create(); await f.vm.create()
    assert.equal(f.io.requests.length, 1)
    assert.equal(f.io.requests[0][0], '/api/v1/devices')
    assert.equal(f.io.requests[0][1].method, 'POST')
    assert.deepEqual(JSON.parse(f.io.requests[0][1].body), { device_code: 'CONE-M-NEW', name: '新主车', device_type: 'master_cone' })
    finish(device); await first
    assert.deepEqual(f.io.realtime, [{ type: 'device_created', timestamp: device.created_at, data: { device } }])
    assert.deepEqual(f.io.emitted, [['saving', true], ['created', device], ['saving', false]])
    assert.equal(f.vm.saving.value, false)
  } finally { f.cleanup() }
})

test('registration failures keep entered fields, show the API error and permit retry', async () => {
  let fail = true
  const f = await setupFixture('../src/components/DeviceRegistration.vue', { gateway: true }, {}, {
    api: () => { if (fail) throw new Error('设备编号已存在'); return device },
  })
  try {
    f.vm.form.value.device_code = device.device_code; f.vm.form.value.name = device.name
    await f.vm.create()
    assert.match(f.vm.error.value, /编号已存在/)
    assert.equal(f.vm.form.value.device_code, device.device_code)
    assert.equal(f.vm.saving.value, false)
    assert.equal(f.io.realtime.length, 0)
    assert.equal(f.io.emitted.some(([event]) => event === 'created'), false)
    fail = false; await f.vm.create()
    assert.equal(f.vm.error.value, '')
    assert.equal(f.io.emitted.filter(([event]) => event === 'created').length, 1)
  } finally { f.cleanup() }
})

test('console restricts registration to controllable device types while management supports slaves', async () => {
  const f = await setupFixture('../src/components/DeviceRegistration.vue', { gateway: true })
  try {
    await f.vm.create()
    assert.match(f.vm.error.value, /填写/)
    f.vm.form.value.device_code = 'CONE-S-NEW'; f.vm.form.value.name = '从桶'; f.vm.form.value.device_type = 'slave_cone'
    await f.vm.create()
    assert.match(f.vm.error.value, /设备类型/)
    assert.equal(f.io.requests.length, 0)
  } finally { f.cleanup() }
  const management = await setupFixture('../src/components/DeviceRegistration.vue')
  try { assert.ok(management.vm.types.value.includes('slave_cone')) }
  finally { management.cleanup() }
})

test('leaving registration ignores a delayed response and does not update another page', async () => {
  let finish
  const pending = new Promise(resolve => { finish = resolve })
  const f = await setupFixture('../src/components/DeviceRegistration.vue', { gateway: true }, {}, { api: () => pending })
  try {
    f.vm.form.value.device_code = device.device_code; f.vm.form.value.name = device.name
    const saving = f.vm.create()
    f.unmount(); finish(device); await saving
    assert.equal(f.io.realtime.length, 0)
    assert.equal(f.io.emitted.some(([event]) => event === 'created'), false)
  } finally { f.cleanup() }
})
