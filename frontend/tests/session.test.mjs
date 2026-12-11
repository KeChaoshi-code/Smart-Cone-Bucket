import test from 'node:test'
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
registerHooks({resolve(specifier, context, nextResolve) {
  try { return nextResolve(specifier, context) }
  catch (error) {
    if (specifier.startsWith('.') && !specifier.endsWith('.ts') && context.parentURL?.endsWith('.ts')) return nextResolve(specifier + '.ts', context)
    throw error
  }
}})
const memory = new Map()
globalThis.sessionStorage = {getItem:key=>memory.get(key)??null,setItem:(key,value)=>memory.set(key,value),removeItem:key=>memory.delete(key)}
globalThis.location = {pathname:'/map'}
globalThis.history = {pushState:(_a,_b,path)=>{location.pathname=path},replaceState:(_a,_b,path)=>{location.pathname=path}}
globalThis.document = {title:'',createElement:()=>({})}
globalThis.window = {addEventListener:()=>{}}
const auth = await import('../src/services/auth.ts')
const router = await import('../src/router.ts')
const { api } = await import('../src/services/api.ts')
const { nextTick } = await import('../node_modules/vue/index.js')
const user = {id:1,username:'fixture',role:'viewer'}
test('protected direct URL returns to requested page after login; logout re-guards', async () => {
  assert.equal(router.route.value, '/login')
  auth.setSession('fixture-token',3600,user)
  await nextTick()
  assert.equal(router.route.value,'/map')
  auth.clearSession()
  await nextTick()
  assert.equal(router.route.value,'/login')
  assert.equal(memory.size,0)
})
test('API attaches Web token and 401 clears session and protected route', async () => {
  auth.setSession('fixture-token',3600,user)
  await nextTick()
  globalThis.fetch = async (_url, options) => {
    assert.equal(options.headers.get('Authorization'),'Bearer fixture-token')
    return new Response(JSON.stringify({error:{message:'凭证过期'}}),{status:401,headers:{'Content-Type':'application/json'}})
  }
  await assert.rejects(api('/api/v1/devices'), /凭证过期/)
  await nextTick()
  assert.equal(auth.accessToken(),null)
  assert.equal(router.route.value,'/login')
})
test('login validation failure reports server message without persisting password', async () => {
  globalThis.fetch = async () => new Response(JSON.stringify({error:{message:'用户名或密码错误'}}),{status:401,headers:{'Content-Type':'application/json'}})
  await assert.rejects(api('/api/v1/auth/login',{method:'POST',body:JSON.stringify({username:'fixture',password:'fictional-password'})}), /用户名或密码错误/)
  assert.equal(auth.accessToken(),null)
})
test('a delayed 401 from an old session cannot log out a newly logged-in user', async () => {
  auth.setSession('old-fixture',3600,user)
  await nextTick()
  let release
  globalThis.fetch = () => new Promise(resolve => { release = resolve })
  const pending = api('/api/v1/devices')
  auth.setSession('new-fixture',3600,user)
  release(new Response('{}',{status:401}))
  await assert.rejects(pending, /会话已变化/)
  assert.equal(auth.accessToken(),'new-fixture')
  auth.clearSession(); await nextTick()
})
test('non-finite or oversized login expiry is rejected', () => {
  for (const ttl of [Infinity,NaN,0,-1,86401]) assert.throws(() => auth.setSession('fixture',ttl,user))
  assert.equal(auth.accessToken(),null)
})
test('user management route is available to admin and guarded for viewers',async()=>{
  auth.setSession('viewer-fixture',3600,user);await nextTick();router.navigate('/users');assert.equal(router.route.value,'/dashboard')
  auth.setSession('admin-fixture',3600,{...user,role:'admin'});await nextTick();router.navigate('/users');assert.equal(router.route.value,'/users')
  auth.clearSession();await nextTick()
})
test('a setup CSRF rejection does not discard an existing login',async()=>{
  auth.setSession('fixture-token',3600,user);await nextTick()
  globalThis.fetch=async()=>new Response(JSON.stringify({error:{message:'配置验证失效'}}),{status:403})
  await assert.rejects(api('/api/v1/auth/setup',{method:'POST',body:'{}'}),/配置验证失效/)
  assert.equal(auth.accessToken(),'fixture-token');auth.clearSession();await nextTick()
})
