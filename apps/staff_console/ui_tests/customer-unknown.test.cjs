'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const {setup,response,deferred,settle,click,value,me}=require('./console.test.cjs');
const customer={id:41,ref:'customer:41',nickname:'同名老板',note:'fixture',bound:false,user_id:null};
const actor={...me,permissions:[...me.permissions,'dispatch.use_console']};
const key='staff-operation-7';
async function customerSetup(opts={}){return setup({me:actor,...opts,fetch:async(u,i,c)=>{
 if(opts.fetch){const r=await opts.fetch(u,i,c);if(r!==undefined)return r;}
 if(u.endsWith('/catalog/'))return response({packages:[{id:2,name:'小时',players:1,max_hours:24,specs:[]}]},200,true);
 if(u.includes('/dispatch/customers/?'))return response({results:[customer]},200,true);
 if(u.includes('/dispatch/orders/?'))return response({results:[],count:0,page:1,pages:1},200,true);
 if(u.endsWith('/quote/'))return response({total_amount_yuan:'20.00',required_players:1,hours:1,quote_version:'a'.repeat(64)},200,true);
 }});}
async function intent(s){await click(s,'[data-panel="dispatch"]');await click(s,'#show-new');value(s,'#new-name','同名老板');value(s,'#new-note','fixture');}
const posts=s=>s.calls.filter(c=>c.url==='/staff/api/dispatch/customers/'&&c.init.method==='POST');
const recoveries=s=>s.calls.filter(c=>/^\/staff\/api\/operations\/[a-f0-9-]+\/$/.test(c.url));
function recovered(id,c=customer){return response({operation_id:id,actor_id:7,status:'succeeded',result:{operation_id:id,body:c}});}

test('customer double click persists actor UUID BEFORE POST; unknown retry queries original key only',async()=>{
 const gate=deferred();let persisted;
 const s=await customerSetup({fetch:(u,i)=>{if(u==='/staff/api/dispatch/customers/'&&i.method==='POST'){persisted=s.w.sessionStorage.getItem(key);return gate.promise;}if(u.startsWith('/staff/api/operations/'))return recovered(JSON.parse(persisted).operation_id);}});
 try{await intent(s);s.d.getElementById('save-customer').click();s.d.getElementById('save-customer').click();await settle();assert.equal(posts(s).length,1);const p=JSON.parse(persisted),b=JSON.parse(posts(s)[0].init.body);assert.equal(p.operation_id,b.operation_id);assert.match(b.operation_id,/^[a-f0-9-]{36}$/);assert.equal(p.actor_id,'7');assert.equal(p.action,'dispatch.create_customer');assert.deepEqual(Object.keys(p).sort(),['action','actor_id','operation_id']);assert.equal(posts(s)[0].init.headers['X-Staff-Actor'],'7');assert.equal(posts(s)[0].init.headers['X-CSRFToken'],'masked-csrf');gate.reject(Error('lost AFTER commit'));await settle();assert.equal(s.w.sessionStorage.getItem(key),persisted);await click(s,'#save-customer');assert.equal(posts(s).length,1);await click(s,'#recover-operation');assert.equal(recoveries(s)[0].url,'/staff/api/operations/'+p.operation_id+'/');assert.equal(s.w.sessionStorage.getItem(key),null);assert.match(s.d.getElementById('selected-customer').textContent,/#?41/);assert.equal(s.d.getElementById('amount').textContent,'未核价');assert.equal(s.d.getElementById('received').checked,false);assert.ok(s.d.getElementById('publish').disabled);}finally{s.close();}
});

test('customer refresh restores original Operation.result body and selected customer for actual quote',async()=>{
 const id='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',saved=JSON.stringify({operation_id:id,actor_id:'7',action:'dispatch.create_customer'});
 const s=await customerSetup({storage:{[key]:saved},fetch:u=>u.startsWith('/staff/api/operations/')?recovered(id):undefined});
 try{assert.ok(s.d.getElementById('entry-fields').disabled);await click(s,'#recover-operation');assert.equal(recoveries(s)[0].url,'/staff/api/operations/'+id+'/');assert.equal(posts(s).length,0);assert.ok(!s.d.getElementById('selected-customer').hidden);await click(s,'[data-panel="dispatch"]');value(s,'#package','2');s.d.getElementById('package').dispatchEvent(new s.w.Event('change'));await click(s,'#quote');const body=JSON.parse(s.calls.find(c=>c.url.endsWith('/quote/')).init.body);assert.equal(body.customer_ref,'customer:41');assert.equal(s.d.getElementById('amount').textContent,'¥20.00');}finally{s.close();}
});

test('customer unknown GET 404 keeps original UUID and never creates another customer',async()=>{
 const s=await customerSetup({fetch:(u,i)=>{if(u==='/staff/api/dispatch/customers/'&&i.method==='POST')throw Error('lost');if(u.startsWith('/staff/api/operations/'))return response('not visible',404);}});
 try{await intent(s);await click(s,'#save-customer');const saved=s.w.sessionStorage.getItem(key);assert.ok(saved);await click(s,'#recover-operation');await click(s,'#save-customer');assert.equal(s.w.sessionStorage.getItem(key),saved);assert.equal(posts(s).length,1);assert.equal(recoveries(s).length,1);}finally{s.close();}
});

test('customer same nickname with explicit NEW intent has distinct UUID, not nickname merging',async()=>{
 const s=await customerSetup({fetch:(u,i)=>u==='/staff/api/dispatch/customers/'&&i.method==='POST'?response({...customer,id:40+posts(s).length,ref:'customer:'+(40+posts(s).length)},201,true):undefined});
 try{await intent(s);await click(s,'#save-customer');assert.equal(s.w.sessionStorage.getItem(key),null);await click(s,'#show-new');value(s,'#new-name','同名老板');value(s,'#new-note','another actual person');await click(s,'#save-customer');assert.equal(posts(s).length,2);const bodies=posts(s).map(c=>JSON.parse(c.init.body));assert.ok(bodies[0].operation_id);assert.notEqual(bodies[0].operation_id,bodies[1].operation_id);assert.equal(bodies[0].nickname,bodies[1].nickname);}finally{s.close();}
});

test('customer timeout then recovery ignores late original POST response and invalidates quote',async()=>{
 const gate=deferred();let id;
 const s=await customerSetup({configure:w=>{const timer=w.setTimeout.bind(w);w.setTimeout=(fn,ms,...args)=>timer(fn,ms===20000?25:ms,...args);},fetch:(u,i)=>{if(u==='/staff/api/dispatch/customers/'&&i.method==='POST'){id=JSON.parse(i.body).operation_id;return gate.promise;}if(u.startsWith('/staff/api/operations/'))return recovered(id);}});
 try{await intent(s);await click(s,'#save-customer');await new Promise(r=>setTimeout(r,40));await settle();assert.equal(JSON.parse(s.w.sessionStorage.getItem(key)).operation_id,id);await click(s,'#recover-operation');assert.match(s.d.getElementById('selected-customer').textContent,/41/);gate.resolve(response({...customer,id:99,ref:'customer:99'},201,true));await settle();assert.match(s.d.getElementById('selected-customer').textContent,/41/);assert.doesNotMatch(s.d.getElementById('selected-customer').textContent,/99/);assert.equal(s.w.sessionStorage.getItem(key),null);assert.equal(posts(s).length,1);}finally{s.close();}
});

test('customer switch at recovery retains old actor key and never queries as the new actor',async()=>{
 let switched=false;
 const s=await customerSetup({fetch:(u,i)=>{if(u==='/staff/api/me/'&&switched)return response({...actor,id:8});if(u==='/staff/api/dispatch/customers/'&&i.method==='POST')throw Error('lost');}});
 try{await intent(s);await click(s,'#save-customer');const saved=s.w.sessionStorage.getItem(key);assert.ok(saved);switched=true;await click(s,'#recover-operation');assert.equal(recoveries(s).length,0);assert.equal(s.w.sessionStorage.getItem(key),saved);assert.equal(posts(s).length,1);assert.ok(!s.d.getElementById('auth-error').hidden);}finally{s.close();}
});

test('customer switched session before create sends zero POSTs',async()=>{
 let switched=false;const s=await customerSetup({fetch:u=>u==='/staff/api/me/'&&switched?response({...actor,id:8}):undefined});
 try{await intent(s);switched=true;await click(s,'#save-customer');assert.equal(posts(s).length,0);assert.equal(s.w.sessionStorage.getItem(key),null);assert.ok(!s.d.getElementById('auth-error').hidden);}finally{s.close();}
});

test('customer late duplicate recovery cannot overwrite a later explicit customer intent',async()=>{
 const id='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',saved=JSON.stringify({operation_id:id,actor_id:'7',action:'dispatch.create_customer'}),first=deferred(),second=deferred();let gets=0;
 const s=await customerSetup({storage:{[key]:saved},fetch:(u,i)=>{if(u.startsWith('/staff/api/operations/'))return ++gets===1?first.promise:second.promise;if(u==='/staff/api/dispatch/customers/'&&i.method==='POST')return response({...customer,id:42,ref:'customer:42'},201,true);}});
 try{s.d.getElementById('recover-operation').click();s.d.getElementById('recover-operation').click();await settle();assert.equal(gets,2);first.resolve(recovered(id));await settle();assert.equal(s.w.sessionStorage.getItem(key),null);await intent(s);await click(s,'#save-customer');assert.match(s.d.getElementById('selected-customer').textContent,/42/);second.resolve(recovered(id));await settle();assert.match(s.d.getElementById('selected-customer').textContent,/42/);assert.equal(posts(s).length,1);}finally{s.close();}
});

test('unified customer pending integration does not leave dispatch locked after another operation completes',async()=>{
 const s=await customerSetup({fetch:(u,i)=>u==='/staff/api/synthetic/'?response({operation_id:JSON.parse(i.body).operation_id}):undefined});
 try{await click(s,'[data-panel="dispatch"]');await s.w.StaffConsole.operate('synthetic','synthetic/',{},'staff_console.access_console');assert.equal(s.w.sessionStorage.getItem(key),null);assert.equal(s.d.getElementById('entry-fields').disabled,false);}finally{s.close();}
});

test('customer malformed legacy success keeps pending instead of inventing selectedCustomer',async()=>{
 const s=await customerSetup({fetch:(u,i)=>u==='/staff/api/dispatch/customers/'&&i.method==='POST'?response({id:41},201,true):undefined});
 try{await intent(s);await click(s,'#save-customer');assert.ok(s.w.sessionStorage.getItem(key));assert.ok(s.d.getElementById('selected-customer').hidden);assert.ok(s.d.getElementById('publish').disabled);}finally{s.close();}
});
