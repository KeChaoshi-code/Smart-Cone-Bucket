import test from 'node:test'
import assert from 'node:assert/strict'
import { roadFromGeocode } from '../src/map/road-name.ts'
import { reverseGeocode } from '../src/map/amap-sdk.ts'
import { wgsToGcj } from '../src/map/coordinates.ts'
import { RoadAutofill } from '../src/services/road-autofill.ts'

test('reverse address prefers a street, otherwise nearest measured road or address fallback',()=>{
  const result={regeocode:{addressComponent:{streetNumber:{street:' 沪渝高速 '}},roads:[{name:'辅路',distance:1}],formattedAddress:'重庆市渝北区'}}
  assert.deepEqual(roadFromGeocode(result),{name:'沪渝高速',kind:'road'})
  delete result.regeocode.addressComponent
  result.regeocode.roads=[{name:'远道路',distance:201},{name:'龙山路',distance:100},{name:'支路',distance:'20'},{name:'未知距离',distance:''}]
  assert.equal(roadFromGeocode(result).name,'支路')
  result.regeocode.roads=[{name:'远道路',distance:500}]
  assert.deepEqual(roadFromGeocode(result),{name:'重庆市渝北区',kind:'address'})
  assert.equal(roadFromGeocode({}),undefined)
})
test('reverse geocoding passes GCJ coordinates to SDK while preserving WGS business point',async()=>{
  const point=[106.55,29.56],original=[...point];let received,options
  const sdk={Geocoder:class{constructor(opts){options=opts}getAddress(p,cb){received=p;cb('complete',{regeocode:{addressComponent:{streetNumber:{street:'服务区连接道'}}}})}}}
  assert.deepEqual(await reverseGeocode(point,sdk),{name:'服务区连接道',kind:'road'})
  assert.deepEqual(received,wgsToGcj(point));assert.deepEqual(point,original);assert.equal(options.extensions,'all')
})
test('existing SDK can load the geocoder lazily; errors stay generic',async()=>{
  const sdk={plugin(names,ready){assert.deepEqual(names,['AMap.Geocoder']);this.Geocoder=class{getAddress(p,cb){cb('no_data','none')}};ready()}}
  assert.equal(await reverseGeocode([106.5,29.5],sdk),undefined)
  sdk.Geocoder=class{getAddress(p,cb){cb('error','private service fixture')}}
  await assert.rejects(reverseGeocode([106.5,29.5],sdk),error=>error.message==='道路查询暂不可用'&&!error.message.includes('private'))
  await assert.rejects(reverseGeocode([NaN,0],sdk),/坐标无效/)
})
test('manual road input wins over a pending map lookup',async()=>{
  const state={name:'',status:'idle'};let release
  const controller=new RoadAutofill(state,()=>new Promise(resolve=>{release=resolve}))
  const task=controller.select([106.5,29.5]);assert.equal(state.status,'loading')
  controller.edit('人工核对的道路');release({name:'自动道路',kind:'road'});await task
  assert.deepEqual(state,{name:'人工核对的道路',status:'manual'})
})
test('changing picked point drops previous road and ignores out-of-order lookup results',async()=>{
  const state={name:'旧道路',status:'road'},resolvers=[]
  const controller=new RoadAutofill(state,()=>new Promise(resolve=>resolvers.push(resolve)))
  const first=controller.select([106.5,29.5]),second=controller.select([121.4,31.2])
  assert.equal(state.name,'');resolvers[1]({name:'上海道路',kind:'road'});await second
  resolvers[0]({name:'重庆道路',kind:'road'});await first
  assert.equal(state.name,'上海道路')
})
test('lookup failures allow manual entry; clearing or closing cancels delayed updates',async()=>{
  const state={name:'',status:'idle'},controller=new RoadAutofill(state,async()=>{throw Error('service unavailable')})
  await controller.select([106.5,29.5]);assert.equal(state.status,'error')
  controller.edit('手动道路');assert.equal(state.name,'手动道路')
  let release;const pending=new RoadAutofill(state,()=>new Promise(resolve=>{release=resolve}))
  const task=pending.select([106.5,29.5]);await pending.select(undefined);release({name:'旧位置',kind:'road'});await task
  assert.deepEqual(state,{name:'',status:'idle'})
  const next=pending.select([106.5,29.5]);pending.cancel();release({name:'已关闭表单',kind:'road'});await next
  assert.equal(state.name,'')
})
