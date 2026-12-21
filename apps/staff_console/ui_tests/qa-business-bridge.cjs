'use strict';
// QA-only: real rendered HTML + frozen JS, transport to Django via JSONL.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {JSDOM}=require(path.join(process.env.STAFF_UI_KIT,'node_modules/jsdom'));
const lines=require('node:readline').createInterface({input:process.stdin})[Symbol.asyncIterator]();
async function recv(){const n=await lines.next();if(n.done)throw Error('bridge closed');return JSON.parse(n.value);}
const send=x=>process.stdout.write(JSON.stringify(x)+'\n');
(async()=>{
 const f=await recv(),dom=new JSDOM(f.html,{url:'http://testserver/staff/',runScripts:'outside-only'}),w=dom.window,d=w.document;
 let lostCustomer=false,customerPosts=0;
 w.confirm=()=>true;
 w.fetch=async(url,init={})=>{
  let body=init.body;
  if(body instanceof w.FormData){const fields={};for(const [k,v] of body.entries())fields[k]=typeof v==='string'?v:{name:'qa.png',type:'image/png',base64:f.image};body={multipart:fields};}
  send({request:{url,method:init.method||'GET',headers:init.headers||{},body}});
  const r=await recv();if(r.error)throw Error(r.error);
  if(url==='/staff/api/dispatch/customers/'&&init.method==='POST'){customerPosts++;if(f.mode==='customer-retry'&&!lostCustomer){lostCustomer=true;throw Error('QA lost response AFTER real DB write');}}
  return {ok:r.status<400,status:r.status,json:async()=>r.json};
 };
 w.eval(fs.readFileSync(path.join(__dirname,'../static/staff_console/console.js'),'utf8'));
 d.dispatchEvent(new w.Event('DOMContentLoaded'));
 const $=id=>d.getElementById(id);
 async function until(fn){const end=Date.now()+12000;while(!fn()){if(Date.now()>end)throw Error('UI timeout: '+$('notice').textContent);await new Promise(r=>setTimeout(r,5));}}
 const click=s=>{const el=d.querySelector(s);assert.ok(el,s);el.click();};
 const submit=id=>$(id).dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 const select=(id,value)=>{const n=$(id);assert.ok([...n.options].some(o=>o.value===String(value)),'real API option missing '+id);n.value=String(value);};
 await until(()=>$('actor-name').textContent===f.display_name&&!d.querySelector('[data-panel="dispatch"]').hidden);
 if(f.mode==='customer-retry'){
  click('[data-panel="dispatch"]');await until(()=>$('package').options.length>1&&$('page-info').textContent.includes('共'));
  click('#show-new');$('new-name').value='QA-unknown-customer';$('new-note').value='QA synthetic only';
  click('#save-customer');await until(()=>$('notice').textContent.includes('客户创建未确认')&&!$('save-customer').disabled);
  // Same visible retry after unknown result; original duplicate assertion retained.
  click('#save-customer');
  // The retry must not POST again. Recover the persisted original UUID via GET.
  const original=JSON.parse(w.sessionStorage.getItem('staff-operation-'+d.body.dataset.actor));
  assert.match(original.operation_id,/^[0-9a-f-]{36}$/);
  assert.equal(customerPosts,1);click('#recover-operation');
  await until(()=>$('notice').textContent.includes('客户档案已创建')&&!$('save-customer').disabled);
  assert.equal(w.sessionStorage.getItem('staff-operation-'+d.body.dataset.actor),null);
  assert.ok(!$('selected-customer').hidden);assert.equal($('amount').textContent,'未核价');
  assert.ok($('publish').disabled);
  send({done:true,customerPosts});w.close();process.exit(0);
 }
 click('[data-panel="diamonds"]');$('boss-query').value=f.boss_name;click('#boss-search');await until(()=>[...$('boss-id').options].some(o=>o.value===String(f.boss_profile_id)));select('boss-id',f.boss_profile_id);
 for(const direction of ['credit','debit']){
  $('diamond-direction').value=direction;$('diamond-direction').dispatchEvent(new w.Event('change'));
  Object.defineProperty($('diamond-file'),'files',{configurable:true,value:[new w.File(['QA binary transport'],'qa.png',{type:'image/png'})]});$('diamond-file').dispatchEvent(new w.Event('change'));
  click('#diamond-upload');await until(()=>$('diamond-evidence').querySelector('a')&&!$('diamond-upload').disabled);
  $('diamonds-amount').value=direction==='credit'?'12.3':'2.1';$('diamonds-reason').value='QA '+direction;$('external-receipt').value='QA-RECEIPT-'+direction;$('service-order').value=f.order_no;
  $('notice').textContent='';submit('diamond-form');await until(()=>$('notice').textContent.includes('钻石调整已完成'));
 }
 click('[data-panel="fines"]');$('fine-query').value=f.player_name;click('#fine-search');await until(()=>[...$('fine-player').options].some(o=>o.value===String(f.player_id)));select('fine-player',f.player_id);
 $('fish-amount').value='5.25';$('fine-reason').value='QA synthetic fine';$('fine-order').value=f.order_no;submit('fine-form');await until(()=>$('notice').textContent.includes('鱼干罚款已记录'));
 click('[data-panel="applications"]');await until(()=>d.querySelector('#applications-rows [data-decision="approve"]'));d.querySelector('#applications-rows textarea').value='QA approve identity';click('#applications-rows [data-decision="approve"]');await until(()=>$('notice').textContent.includes('审核已完成')&&!d.querySelector('#applications-rows [data-decision="approve"]'));
 click('[data-panel="updates"]');await until(()=>d.querySelector('#updates-rows [data-decision="approve"]'));d.querySelector('#updates-rows textarea').value='QA approve profile';$('notice').textContent='';click('#updates-rows [data-decision="approve"]');await until(()=>$('notice').textContent.includes('审核已完成')&&!d.querySelector('#updates-rows [data-decision="approve"]'));
 click('[data-panel="dispatch"]');await until(()=>$('package').options.length>1&&d.querySelector('#customer-results button'));click('#customer-results button');select('package',f.package_id);$('package').dispatchEvent(new w.Event('change'));$('hours').value='1';$('game-id').value='QA-GAME';$('boss-note').value='QA synthetic dispatch';
 click('#quote');await until(()=>$('amount').textContent.startsWith('¥'));$('received').checked=true;$('receipt-note').value='QA verified fixture receipt';$('receipt-note').dispatchEvent(new w.Event('input'));click('#publish');await until(()=>$('notice').textContent.includes('派单成功'));
 click('[data-panel="replace"]');$('replace-order').value=f.order_no;click('#load-replace-order');await until(()=>$('outgoing-member').options.length>1);select('outgoing-member',f.member_id);
 $('replacement-query').value=f.incoming_name;click('#replacement-search');await until(()=>[...$('incoming-player').options].some(o=>o.value===String(f.incoming_id)));select('incoming-player',f.incoming_id);$('replace-reason').value='QA genuine UI replace';$('notice').textContent='';submit('replace-form');await until(()=>$('notice').textContent.includes('换人已完成')&&$('outgoing-member').textContent.includes(f.incoming_name));
 send({done:true,customerPosts});w.close();process.exit(0);
})().catch(e=>{send({failure:String(e.stack)});process.exit(1);});
