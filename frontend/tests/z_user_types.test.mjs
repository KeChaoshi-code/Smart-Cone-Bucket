import test from 'node:test'
import assert from 'node:assert/strict'
import { accountCreateBody } from '../src/services/users.ts'
import { setupFixture } from './sfc-fixture.mjs'

test('App account payload cannot inherit a platform administrator role', () => {
  const form = {username:' app-user ',password:'fixture-password',confirm_password:'fixture-password',role:'admin',account_type:'app'}
  assert.equal(accountCreateBody(form).role, 'viewer')
  assert.equal(accountCreateBody(form).account_type, 'app')
  assert.equal(accountCreateBody(form).username, 'app-user')
  assert.equal(accountCreateBody({...form,account_type:'web'}).role, 'admin')
})

test('user creation posts the chosen account purpose and clears its passwords', async () => {
  let finish
  const pending = new Promise(resolve => { finish=resolve })
  const f = await setupFixture('../src/views/UsersView.vue', {}, {}, {api:(_path, options)=>options?.method==='POST'?pending:[]})
  try {
    f.vm.beginCreate('app')
    f.vm.form.username='app-fixture';f.vm.form.password='fixture-password';f.vm.form.confirm_password='fixture-password'
    const first=f.vm.create();await f.vm.create()
    const posts=f.io.requests.filter(([,options])=>options?.method==='POST')
    assert.equal(posts.length,1)
    assert.equal(JSON.parse(posts[0][1].body).account_type,'app')
    assert.equal(JSON.parse(posts[0][1].body).role,'viewer')
    finish({});await first
    assert.equal(f.vm.form.password,'');assert.equal(f.vm.form.confirm_password,'')
    assert.equal(f.vm.open.value,false)
    f.vm.beginCreate('web')
    assert.equal(f.vm.form.account_type,'web');assert.equal(f.vm.form.role,'operator')
  } finally {f.cleanup()}
})
