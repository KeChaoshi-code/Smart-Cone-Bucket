import test from 'node:test'
import assert from 'node:assert/strict'
import { nextTick } from 'vue'
import { setupFixture } from './sfc-fixture.mjs'

function storage() {
  const previous = globalThis.localStorage
  const values = new Map()
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) }
  return { values, restore() { if (previous === undefined) delete globalThis.localStorage; else globalThis.localStorage = previous } }
}

test('guide appears without waiting for business data and acknowledgement survives remount', async () => {
  const saved = storage()
  let f
  try {
    f = await setupFixture('../src/components/GettingStarted.vue')
    assert.equal(f.vm.visible.value, true)
    f.vm.acknowledge()
    assert.equal(f.vm.visible.value, false)
    assert.deepEqual([...saved.values.values()], ['acknowledged'])
    f.cleanup()
    f = await setupFixture('../src/components/GettingStarted.vue')
    assert.equal(f.vm.visible.value, false)
    f.vm.show()
    assert.equal(f.vm.visible.value, true)
    f.vm.acknowledge()
    assert.equal(f.vm.visible.value, false)
  } finally { f?.cleanup(); saved.restore() }
})

test('guide acknowledgement is scoped to the account and role and is hidden while logged out', async () => {
  const saved = storage()
  const f = await setupFixture('../src/components/GettingStarted.vue')
  try {
    const original = f.io.session.value
    f.vm.acknowledge()
    f.io.session.value = null; await nextTick()
    f.vm.show()
    assert.equal(f.vm.visible.value, false)
    f.io.session.value = { user: { id: 2, username: 'reader', role: 'viewer' } }; await nextTick()
    assert.equal(f.vm.visible.value, true)
    assert.match(f.vm.steps.value[0].text, /请联系管理员/)
    assert.match(f.vm.steps.value[1].text, /查看/)
    f.vm.acknowledge()
    f.io.session.value = original; await nextTick()
    assert.equal(f.vm.visible.value, false)
    f.io.session.value = { user: { ...original.user, role: 'operator' } }; await nextTick()
    assert.equal(f.vm.visible.value, true)
  } finally { f.cleanup(); saved.restore() }
})

test('unavailable browser storage does not prevent acknowledgement or reopening the guide', async () => {
  const previous = globalThis.localStorage
  globalThis.localStorage = { getItem() { throw new Error('storage unavailable') }, setItem() { throw new Error('storage unavailable') } }
  let f
  try {
    f = await setupFixture('../src/components/GettingStarted.vue')
    assert.equal(f.vm.visible.value, true)
    assert.doesNotThrow(() => f.vm.acknowledge())
    assert.equal(f.vm.visible.value, false)
    const original = f.io.session.value
    f.io.session.value = null; await nextTick()
    f.io.session.value = original; await nextTick()
    assert.equal(f.vm.visible.value, false)
    f.vm.show()
    assert.equal(f.vm.visible.value, true)
  } finally {
    f?.cleanup()
    if (previous === undefined) delete globalThis.localStorage; else globalThis.localStorage = previous
  }
})
