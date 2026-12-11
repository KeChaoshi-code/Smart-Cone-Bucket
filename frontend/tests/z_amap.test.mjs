import test from 'node:test'
import assert from 'node:assert/strict'
import { wgsToGcj, gcjToWgs } from '../src/map/coordinates.ts'
import { project, unproject } from '../src/map/projection.ts'
import { tileScale, zoomAt } from '../src/map/viewport.ts'
import { amapProxies } from '../amap-proxy.ts'

test('GCJ display and picked points preserve WGS84 business positions in mainland cities', () => {
  for (const point of [[116.404,39.915],[106.5516,29.563],[121.4737,31.2304],[113.2644,23.1291]]) {
    const original = [...point], displayed = wgsToGcj(point), saved = gcjToWgs(displayed)
    assert.ok(Math.abs(displayed[0]-point[0])>0.001)
    assert.ok(Math.abs(saved[0]-point[0])<1e-7)
    assert.ok(Math.abs(saved[1]-point[1])<1e-7)
    assert.deepEqual(point,original)
  }
  // Published upstream reference vector, independent of our inverse.
  const beijing = wgsToGcj([116.404,39.915])
  assert.ok(Math.abs(beijing[0]-116.41024449916938)<1e-10)
  assert.ok(Math.abs(beijing[1]-39.91640428150164)<1e-10)
})
test('international points remain unchanged and malformed coordinates cannot be picked', () => {
  for (const point of [[-73.985,40.75],[0,0],[151.2,-33.86]]) {
    assert.deepEqual(wgsToGcj(point),point);assert.deepEqual(gcjToWgs(point),point)
  }
  for (const point of [[NaN,0],[0,Infinity],[181,0],[0,-91]]) {
    assert.throws(()=>wgsToGcj(point));assert.throws(()=>gcjToWgs(point))
  }
})
test('wheel zoom keeps the geographical point under the cursor in place', () => {
  const center=project([106.5516,29.563]), anchor=[160,-85], oldZoom=15
  const before=unproject([center[0]+anchor[0]/2**oldZoom,center[1]+anchor[1]/2**oldZoom])
  const changed=zoomAt(center,oldZoom,19,anchor)
  const after=unproject([changed.center[0]+anchor[0]/2**changed.zoom,changed.center[1]+anchor[1]/2**changed.zoom])
  assert.ok(Math.abs(before[0]-after[0])<1e-9);assert.ok(Math.abs(before[1]-after[1])<1e-9)
})
test('street close-up scales existing tiles without requesting unsupported tile levels', () => {
  assert.deepEqual(tileScale(22),{level:19,count:2**19,size:2048})
  assert.equal(zoomAt([128,128],24,26,[20,20]).zoom,24)
  assert.deepEqual(zoomAt([128,128],24,26,[20,20]).center,[128,128])
  assert.deepEqual(tileScale(24),{level:19,count:2**19,size:8192})
})
test('AMap proxy injects server code and removes user supplied code and app credentials', () => {
  const routes=amapProxies('private-security-fixture')
  for (const [path,route] of Object.entries(routes)) {
    let callback
    route.configure({on(name,handler){if(name==='proxyReq')callback=handler}}, {})
    const removed=[]
    const request={path:'/v3/place/text?key=public-key&jscode=user-value&keywords=road',removeHeader(name){removed.push(name)}}
    callback(request)
    const query=new URL(request.path,'https://fixture')
    assert.deepEqual(query.searchParams.getAll('jscode'),['private-security-fixture'])
    assert.equal(query.searchParams.get('key'),'public-key')
    assert.deepEqual(removed,['authorization','cookie'])
    assert.ok(['https://webapi.amap.com','https://restapi.amap.com'].includes(route.target))
    assert.ok(!route.rewrite(path).startsWith('/_AMapService'))
  }
})
test('AMap proxy failures cannot place a security code in Vite diagnostics', () => {
  const route=amapProxies('private-security-fixture')['/_AMapService/']
  let failure
  route.configure({on(name,callback){if(name==='error')failure=callback}}, {})
  const error=new Error('upstream URL private-security-fixture'),request={url:'/path?jscode=private-security-fixture'}
  failure(error,request)
  assert.ok(![error.message,error.stack,request.url].join(' ').includes('private-security-fixture'))
})
