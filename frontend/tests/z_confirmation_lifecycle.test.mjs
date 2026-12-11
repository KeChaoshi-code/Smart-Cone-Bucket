import test from 'node:test'
import assert from 'node:assert/strict'
import { setupFixture } from './sfc-fixture.mjs'

const cases = [
  ['../src/views/EventsView.vue', {}, f => f.vm.transition(1, '事件', 'activate')],
  ['../src/views/TriangleTasksView.vue', {}, f => f.vm.action(1, 'start')],
  ['../src/views/AlarmsView.vue', {}, f => f.vm.action(1, 'acknowledge')],
  ['../src/components/EventWorkflow.vue', { event: { id: 1, event_status: 'pending' } }, f => f.vm.transition('activate')],
  ['../src/views/ConeOperationsView.vue', {}, f => f.vm.action(f.operation, 'pause')],
  ['../src/views/ConeOperationsView.vue', {}, f => { f.vm.selectedId.value = 1; return f.vm.remove({ device_id: 2 }) }],
]
for (const [path, props, run] of cases) {
  test(`${path.split('/').at(-1)} cancels a pending mutation when leaving the page`, async () => {
    const f = await setupFixture(path, props)
    try {
      const pending = run(f)
      assert.equal(f.io.confirmations, 1)
      f.unmount(); f.resolve({ value: '现场确认' }); await pending
      assert.equal(f.io.requests.filter(([, options]) => options?.method && options.method !== 'GET').length, 0)
    } finally { f.cleanup() }
  })
}
