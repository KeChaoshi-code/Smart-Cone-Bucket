import test from 'node:test'
import assert from 'node:assert/strict'
import { nextTick, reactive } from 'vue'
import { setupFixture } from './sfc-fixture.mjs'

const event = {id:17,title:'道路现场',event_status:'pending',location:{type:'Point',coordinates:[106.55,29.56]}}

test('locating a table event clears an unrelated map area and scrolls to the event without writing data', async () => {
  const f = await setupFixture('../src/views/EventsView.vue', {}, {events:[event]})
  try {
    let scrolls = 0
    f.vm.mapSection.value = {scrollIntoView(){scrolls++}}
    f.vm.area.value = {kind:'place',name:'其他城市',position:[121.4,31.2],radiusKm:5}
    f.vm.search.value = '旧搜索'
    f.vm.status.value = 'closed'
    f.vm.page.value = 3
    f.vm.locateEvent(event.id)
    await nextTick()
    assert.equal(f.vm.area.value,undefined)
    assert.equal(f.vm.search.value,'')
    assert.equal(f.vm.status.value,'')
    assert.equal(f.vm.page.value,1)
    assert.deepEqual(f.vm.focus.value.position,event.location.coordinates)
    assert.equal(f.vm.focusedEvent.value.id,event.id)
    assert.equal(scrolls,1)
    assert.equal(f.io.requests.length,0)
    f.vm.locateEvent(999)
    await nextTick()
    assert.equal(scrolls,1)
  } finally {f.cleanup()}
})

test('event detail focuses updated coordinates and can switch back to all facilities without writing data', async () => {
  const props=reactive({event:structuredClone(event)})
  const f=await setupFixture('../src/components/EventScene.vue',props)
  try {
    let fits=0
    f.vm.map.value={fitBounds(){fits++}}
    f.vm.overview()
    assert.equal(f.vm.focus.value,undefined)
    assert.equal(fits,1)
    props.event.location.coordinates=[106.56,29.57]
    await nextTick()
    assert.deepEqual(f.vm.focus.value.position,[106.56,29.57])
    assert.equal(f.vm.focus.value.id,event.id)
    assert.equal(f.io.requests.length,0)
  } finally {f.cleanup()}
})
