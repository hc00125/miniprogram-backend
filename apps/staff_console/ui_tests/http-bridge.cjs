/* Real Django Client HTTP/ORM responses over stdio, never fixture DTOs. */
'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const readline=require('node:readline');
const {JSDOM}=require(path.join(process.env.STAFF_UI_KIT,'node_modules/jsdom'));
const lines=readline.createInterface({input:process.stdin})[Symbol.asyncIterator]();
async function receive(){const line=await lines.next();if(line.done)throw new Error('backend bridge closed');return JSON.parse(line.value);}
const send=value=>process.stdout.write(JSON.stringify(value)+'\n');
(async()=>{
 const fixture=await receive(),dom=new JSDOM(fixture.html,{url:'http://testserver/staff/',runScripts:'outside-only'}),w=dom.window,d=w.document;
 let losePassword=true,posts=0;
 w.confirm=()=>true;
 w.fetch=async(url,init={})=>{
  let body=init.body;
  if(body instanceof w.FormData){const fields={};for(const [key,value] of body.entries())fields[key]=typeof value==='string'?value:{base64:fixture.image,name:'proof.png',type:'image/png'};body={multipart:fields};}
  send({request:{url,method:init.method||'GET',headers:init.headers||{},body}});
  const r=await receive();if(r.error)throw new Error(r.error);
  if(init.method==='POST')posts++;
  if(url.endsWith('/password/change/')&&losePassword){losePassword=false;throw new Error('intentional lost response after real DB commit');}
  return {ok:r.status<400,status:r.status,json:async()=>r.json};
 };
 w.eval(fs.readFileSync(path.join(__dirname,'../static/staff_console/console.js'),'utf8'));
 d.dispatchEvent(new w.Event('DOMContentLoaded'));
 async function until(predicate){const deadline=Date.now()+10000;while(!predicate()){if(Date.now()>deadline)throw new Error('UI event did not finish');await new Promise(r=>setTimeout(r,5));}}
 const click=selector=>{const node=d.querySelector(selector);assert.ok(node);node.click();};
 await until(()=>!d.querySelector('[data-panel="password"]').hidden && d.getElementById('actor-name').textContent===fixture.display_name);
 click('[data-panel="accounts"]');await until(()=>d.querySelectorAll('#account-rows article').length===25);
 for(let page=2;page<=9;page++){click('#accounts-pager button:last-child');await until(()=>d.getElementById('accounts-pager').textContent.includes(page+' / 9'));}
 assert.equal(d.querySelectorAll('#account-rows article').length,7);
 assert.ok(d.getElementById('account-rows').textContent.includes('#'+fixture.last_user_id));
 click('#account-rows [data-account-status]');await until(()=>d.getElementById('notice').textContent.includes('账号操作已完成'));
 const form=new w.FormData();form.append('purpose','credit_boss');form.append('file',new w.File(['binary transport boundary'],'proof.png',{type:'image/png'}));
 const upload=await w.StaffConsole.api('evidence/',form);assert.equal(upload.mime,'image/png');assert.equal(upload.file_url,'/staff/api/evidence/'+upload.id+'/file/');
 click('[data-panel="password"]');d.getElementById('current-password').value=fixture.old_password;d.getElementById('new-password').value=fixture.new_password;d.getElementById('confirm-password').value=fixture.new_password;
 d.getElementById('password-change-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 await until(()=>d.getElementById('notice').textContent.includes('未知'));
 const key='staff-operation-'+fixture.actor_id,saved=w.sessionStorage.getItem(key),pending=JSON.parse(saved);
 assert.deepEqual(Object.keys(pending).sort(),['action','actor_id','operation_id']);assert.ok(!saved.includes(fixture.old_password)&&!saved.includes(fixture.new_password));
 for(const id of ['current-password','new-password','confirm-password'])assert.equal(d.getElementById(id).value,'');
 click('#recover-operation');await until(()=>w.sessionStorage.getItem(key)===null);
 assert.ok(d.getElementById('notice').textContent.includes('已核实原操作成功'));
 assert.equal(posts,3);
 send({done:true,operation_id:pending.operation_id,upload_id:upload.id,posts});w.close();process.exit(0);
})().catch(()=>{send({failure:'Real UI/HTTP integration assertion failed'});process.exit(1);});
