import test from 'node:test'
import assert from 'node:assert/strict'
import { searchDistricts, searchLocations, searchPlaces } from '../src/map/amap-sdk.ts'
import { areaPoints, distanceMeters, matchesEvent, withinArea } from '../src/map/search-area.ts'
import { wgsToGcj } from '../src/map/coordinates.ts'
import { fitViewport } from '../src/map/viewport.ts'
import { project, worldDelta } from '../src/map/projection.ts'

const square = [[0,0],[2,0],[2,2],[0,2]]
test('city filtering uses polygon boundaries, includes edges and disjoint islands', () => {
  const city={kind:'city',position:[0,0],boundaries:[[[0,0],[2,0],[0,2]],[[4,4],[5,4],[5,5],[4,5]]]}
  for (const point of [[.2,.2],[1,0],[4.5,4.5],[0,0]]) assert.equal(withinArea(point,city),true)
  for (const point of [[1.8,1.8],[3,3],[6,6],[NaN,1]]) assert.equal(withinArea(point,city),false)
  assert.equal(withinArea([0,0],{kind:'city',position:[0,0],boundaries:[]}),false)
})
test('road/service-area location scopes only the selected distance, not the whole road', () => {
  const place={kind:'place',position:[106.5,29.5],radiusM:500}
  assert.equal(withinArea([106.5,29.504],place),true)
  assert.equal(withinArea([106.5,29.506],place),false)
  assert.equal(withinArea([106.5,29.506],{...place,radiusM:2000}),true)
  assert.ok(distanceMeters([0,0],[0,1])>111000)
  assert.ok(distanceMeters([180,0],[-180,0])<1e-8)
  assert.equal(areaPoints(place).length,2)
})
test('event search matches roads and descriptions, multiple words and empty trimmed input', () => {
  const event={event_code:'Event-A',title:'服务区车辆故障',road_name:'G50 沪渝高速',description:'重庆方向入口',event_type:'vehicle_breakdown'}
  for (const q of ['服务区','G50','重庆 入口','event-a','  ']) assert.equal(matchesEvent(event,q),true)
  assert.equal(matchesEvent(event,'上海'),false)
})
test('city fit keeps every boundary visible while respecting the supported zoom range', () => {
  const points=[[105,28],[109,32]], view=fitViewport(points,900,600)
  assert.ok(view.zoom<10)
  for (const p of points) {const xy=project(p);assert.ok(Math.abs(worldDelta(xy[0]-view.center[0]))*2**view.zoom<=370);assert.ok(Math.abs(xy[1]-view.center[1])*2**view.zoom<=220)}
  assert.equal(fitViewport([],900,600),undefined)
  assert.equal(fitViewport([[121,31]],900,600).zoom,17)
})
const lnglat = point => ({getLng:()=>point[0],getLat:()=>point[1]})
test('municipalities and map search coordinates convert to WGS84 without invented boundaries', async () => {
  const original=[106.55,29.56], center=wgsToGcj(original), ring=square.map(p=>lnglat(wgsToGcj([106+p[0]*.01,29+p[1]*.01])))
  const sdk={DistrictSearch:class{search(q,cb){cb('complete',{districtList:[{adcode:'500000',name:'重庆市',level:'province',center:lnglat(center),boundaries:[ring]}]})}},PlaceSearch:class{search(q,cb){cb('complete',{poiList:{pois:[{id:'svc',name:'服务区',location:lnglat(center)}]}})}}}
  const results=await searchLocations('重庆',undefined,sdk)
  assert.deepEqual(results.map(r=>r.kind),['city','place'])
  assert.ok(Math.abs(results[0].position[0]-original[0])<1e-7)
  assert.equal(results[0].boundaries[0].length,4)
  assert.ok(Math.abs(results[1].position[1]-original[1])<1e-7)
  assert.equal((await searchDistricts('上海',sdk)).length,0)
})
test('POI queries retain city context and survive failed district service',async()=>{
  let options
  const sdk={DistrictSearch:class{search(q,cb){cb('error','upstream')}},PlaceSearch:class{constructor(o){options=o}search(q,cb){cb('complete',{poiList:{pois:[{id:'road',name:q,location:lnglat([121.4,31.2])}]}})}}}
  assert.equal((await searchLocations('服务区','上海市',sdk))[0].kind,'place')
  assert.equal(options.city,'上海市');assert.equal(options.citylimit,true)
  sdk.PlaceSearch=class{search(q,cb){cb('error','upstream')}}
  await assert.rejects(searchLocations('G50',undefined,sdk),/暂不可用/)
})
test('malformed SDK results reject safely and unknown cities cannot remove all business records',async()=>{
  const sdk={DistrictSearch:class{search(q,cb){cb('complete',{districtList:[{adcode:'x',name:q,level:'province',center:lnglat([100,30])}]})}},PlaceSearch:class{search(q,cb){cb('complete',{poiList:{pois:[{id:'bad',name:'bad',location:{getLng(){throw Error('private fixture')},getLat:()=>1}}]}})}}}
  assert.deepEqual(await searchDistricts('四川',sdk),[])
  await assert.rejects(searchPlaces('road',undefined,sdk),/结果无效/)
})
