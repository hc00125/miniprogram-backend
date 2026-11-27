'use strict';
// Render actual Django templates without a DB, production settings or HTTP.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path');
const {spawnSync}=require('node:child_process');
const {JSDOM}=require(path.join(process.env.STAFF_UI_KIT||path.resolve(__dirname,'../../../../evidence/kit'),'node_modules/jsdom'));
const templates=path.resolve(__dirname,'../templates/staff_console');
const program=`
import json,sys
from django.conf import settings
settings.configure(STATIC_URL='/static/',INSTALLED_APPS=[],USE_I18N=False,SECRET_KEY='isolated-template-test-only')
import django
django.setup()
from django import forms
from django.template import Engine,Context
class LoginForm(forms.Form):
    username=forms.CharField()
    password=forms.CharField()
form=LoginForm({'username':'isolated','password':''})
form.is_valid()
engine=Engine(dirs=[sys.argv[1]],libraries={'static':'django.templatetags.static'})
context={'staff_actor_id':7,'staff_display_name':'<img src=x onerror=alert(1)>','staff_permissions':['staff_console.access_console'],'csrf_token':'z'*32,'form':form,'error':'<script>unsafe</script>'}
print(json.dumps({name:engine.get_template(name).render(Context(context)) for name in ['login.html','index.html']}))
`;
const rendered=spawnSync(process.env.STAFF_UI_PYTHON||'/usr/bin/python3.9',['-c',program,templates],{encoding:'utf8',timeout:30000});
test('real Django login render retains CSRF and escapes failure text',()=>{assert.equal(rendered.status,0,rendered.stderr);const html=JSON.parse(rendered.stdout)['login.html'];const dom=new JSDOM(html),d=dom.window.document;try{assert.equal(d.querySelector('form').method,'post');assert.equal(d.querySelector('form').getAttribute('action'),'/staff/login/');assert.equal(d.querySelector('[name=csrfmiddlewaretoken]').value,'z'.repeat(32));assert.ok(d.querySelector('[role=alert]'));assert.match(d.body.textContent,/<script>unsafe<\/script>/);assert.equal(d.querySelector('script'),null);assert.equal(d.querySelector('[name=password]').type,'password');}finally{dom.window.close();}});
test('real Django index render escapes actor and has unique IDs and logout CSRF',()=>{assert.equal(rendered.status,0,rendered.stderr);const html=JSON.parse(rendered.stdout)['index.html'];const dom=new JSDOM(html),d=dom.window.document;try{assert.equal(d.body.dataset.actor,'7');assert.equal(d.querySelector('#actor-name').textContent,'<img src=x onerror=alert(1)>');assert.equal(d.querySelector('#actor-name img'),null);const ids=[...d.querySelectorAll('[id]')].map(n=>n.id);assert.equal(new Set(ids).size,ids.length);assert.equal(d.querySelector('form[action="/staff/logout/"] [name=csrfmiddlewaretoken]').value,'z'.repeat(32));assert.equal(d.querySelector('iframe'),null);assert.equal(d.querySelectorAll('[data-permission]').length,7);assert.ok(d.querySelector('meta[name=viewport]'));assert.equal(d.querySelector('script').getAttribute('src'),'/static/staff_console/console.js?v=1');}finally{dom.window.close();}});
