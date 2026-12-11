import test from 'node:test'
import assert from 'node:assert/strict'
import { setupFixture } from './sfc-fixture.mjs'

const fixture = () => setupFixture('../src/components/DeviceEditor.vue', { device: { id: 7, name: '设备', enabled: true } })

test('device and credential confirmations permit only one write while pending', async () => {
  for (const action of ['credential', 'save']) {
    const f = await fixture()
    try {
      f.vm.enabled.value = false
      const run = () => action === 'credential' ? f.vm.credential(false) : f.vm.save()
      const first = run(), second = run()
      f.resolve(); await Promise.all([first, second])
      assert.equal(f.io.confirmations, 1)
      assert.equal(f.io.requests.length, 1)
      if (action === 'credential') assert.equal(f.vm.token.value, 'new-fixture-token')
      assert.equal(f.vm.busy.value, false)
    } finally { f.cleanup() }
  }
})

test('closing the editor during confirmation prevents subsequent writes', async () => {
  for (const action of ['credential', 'save']) {
    const f = await fixture()
    try {
      f.vm.enabled.value = false
      const pending = action === 'credential' ? f.vm.credential(true) : f.vm.save()
      f.unmount(); f.resolve(); await pending
      assert.equal(f.io.requests.length, 0)
      assert.equal(f.vm.token.value, '')
    } finally { f.cleanup() }
  }
})

test('cancelling confirmation releases the editor without issuing requests', async () => {
  const f = await fixture()
  try {
    const pending = f.vm.credential(false)
    f.reject('cancel'); await pending
    assert.equal(f.io.requests.length, 0)
    assert.equal(f.vm.busy.value, false)
  } finally { f.cleanup() }
})

test('pairing codes are configured per device and cleared after saving or closing', async () => {
  const f = await setupFixture('../src/components/DeviceEditor.vue', {device:{id:7,device_code:'SLAVE-TEST',name:'从桶',enabled:true,device_type:'slave_cone'}})
  try {
    f.vm.bindingCode.value='fixture-pair-code'
    await f.vm.saveBindingCode()
    const [path,options]=f.io.requests[0]
    assert.equal(path,'/api/v1/gateway/devices/SLAVE-TEST/binding-code')
    assert.equal(options.method,'PUT')
    assert.deepEqual(JSON.parse(options.body),{binding_code:'fixture-pair-code'})
    assert.equal(f.vm.bindingCode.value,'')
    assert.match(f.vm.bindingNotice.value,/SLAVE-TEST/)
    f.vm.bindingCode.value='unsaved-fixture'
    f.unmount()
    assert.equal(f.vm.bindingCode.value,'')
  } finally {f.cleanup()}
})
