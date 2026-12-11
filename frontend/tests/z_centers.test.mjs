import test from 'node:test'
import assert from 'node:assert/strict'
import { nextTick } from 'vue'
import { workspaceSection } from '../src/services/workspace.ts'
import { setupFixture } from './sfc-fixture.mjs'

test('legacy binding and debug URLs select their shared navigation sections', () => {
  assert.equal(workspaceSection('/device-bindings'), '/devices')
  assert.equal(workspaceSection('/port-debug'), '/gateway-console')
  assert.equal(workspaceSection('/devices'), '/devices')
  assert.equal(workspaceSection('/events'), '/events')
})

test('device center only exposes the binding panel to administrators', async () => {
  const f = await setupFixture('../src/views/DeviceCenterView.vue')
  try {
    f.io.route.value = '/device-bindings'; await nextTick()
    assert.equal(f.vm.bindings.value, true)
    f.io.session.value = {user:{id:2,role:'viewer'}}; await nextTick()
    assert.equal(f.vm.bindings.value, false)
  } finally { f.cleanup() }
})

test('debug center retains selected device context across control and message tabs', async () => {
  const f = await setupFixture('../src/views/DebugCenterView.vue')
  try {
    f.io.route.value = '/port-debug'
    f.io.routeQuery.value = new URLSearchParams('device=CONE-M-002'); await nextTick()
    assert.equal(f.vm.messages.value, true)
    assert.equal(f.vm.target('/gateway-console'), '/gateway-console?device=CONE-M-002')
    f.io.route.value = '/gateway-console'; await nextTick()
    assert.equal(f.vm.messages.value, false)
    assert.equal(f.vm.target('/port-debug'), '/port-debug?device=CONE-M-002')
  } finally { f.cleanup() }
})
