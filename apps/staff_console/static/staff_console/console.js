/* Contract v1.1: standalone same-origin session UI. */
(function(root){
'use strict';
if(!root.document)return;
const d=root.document,$=id=>d.getElementById(id);
let started=false,actor=null,epoch=0,stopped=false;
function text(tag,value){const n=d.createElement(tag);n.textContent=String(value??'');return n;}
function notice(message,error=false,view=null){
 $('notice').textContent=message;$('notice').className=error?'error':'notice';$('notice').hidden=false;
 if($('detail-dialog')&&!$('detail-dialog').hidden&&(!view||ownsAdjustmentView(view))){const feedback=$('detail-feedback');feedback.textContent=message;feedback.className=error?'error':'notice';feedback.hidden=false;}
}
function stop(message){stopped=true;closeDispatchDetail(false);epoch++;actor=null;d.querySelectorAll('nav button,[data-panel="password"]').forEach(n=>n.hidden=true);d.querySelectorAll('main .panel').forEach(n=>n.hidden=true);$('auth-error').hidden=false;notice(message,true);}
async function api(path,body,legacy=false,permission='staff_console.access_console'){
 const generation=epoch,controller=new root.AbortController();let timer,expired=false;
 const init={method:body?'POST':'GET',credentials:'same-origin',cache:'no-store',headers:{},signal:controller.signal};
 if(body){const token=d.querySelector('[name=csrfmiddlewaretoken]')?.value;if(!token)throw new Error('缺少CSRF令牌，请重新加载登录页面');await identity(permission);if(generation!==epoch||stopped)throw new Error('账号已变更');if(customBlocked()&&path!=='dispatch/custom/orders/')throw new Error('原自定义派单待核实，禁止新的写入');if(path==='dispatch/custom/orders/'){guardCustomStorage(customPending);if(customCanonical(body)!==customCanonical(customPending.payload))throw new Error('原自定义完整请求不一致；不发送');}if(path.endsWith('/renewal-total-adjustments/')){guardTotalStorage(pending);if(!pending||path!=='dispatch/'+totalIntent(pending)||JSON.stringify(body)!==JSON.stringify(pending.payload))throw new Error('原累计请求与持久化意图不一致；不发送');}init.headers['X-Staff-Actor']=String(actor.id);init.headers['X-CSRFToken']=token;if(body instanceof root.FormData)init.body=body;else {init.headers['Content-Type']='application/json';init.body=JSON.stringify(body);}}
 function current(){if(expired||generation!==epoch||stopped)throw new Error('请求已过期或账号已变更，忽略旧响应');}
 const request=async()=>{const r=await root.fetch('/staff/api/'+path,init);current();let result;try{result=await r.json();}catch(_){if(r.ok)throw new Error('响应格式异常，结果未知，请核实原操作');result={error:{message:'服务器拒绝请求；请检查会话、权限及CSRF'}};}current();if(r.status===409&&(result.error?.code||result.code)==='identity_changed')stop('登录账号已切换，旧页面停止操作；请重新登录。');if(r.status===401||r.status===403)stop('登录失效、权限不足或CSRF校验失败，请重新登录；未知操作按原账号保留。');if(!r.ok||(!legacy&&result.ok!==true)){const e=new Error(result.error?.message||result.detail||'请求失败');e.status=r.status;throw e;}return legacy?result:result.data;};
 try{return await Promise.race([request(),new Promise((_,reject)=>{timer=root.setTimeout(()=>{expired=true;controller.abort();reject(new Error('请求超时，结果未知，请核实原操作'));},20000);})]);}finally{root.clearTimeout(timer);}
}
async function boot(){if(started||!$('actor-name'))return;started=true;try{actor=await api('me/');if(String(actor.id)!==d.body.dataset.actor){stop('当前登录账号已变更，请重新登录工作台');return;}if(!actor.permissions.includes('staff_console.access_console')){stop('工作台访问资格已撤销');return;}$('actor-name').textContent=actor.display_name;d.querySelectorAll('[data-permission]').forEach(n=>{n.hidden=!n.dataset.permission.split(' ').some(p=>actor.permissions.includes(p));});$('permission-summary').textContent=actor.permissions.join(' · ');installFinance();installFines();installReviews();installReplace();installDispatch();installTargeted();installCustom();installAccounts();installPlayerRemovals();installPassword();installAudit();applyPermissions();d.querySelector('[data-panel="password"]').hidden=false;restorePending();restoreTotalReceipt();pendingControls();dispatchControls();if($('recover-operation'))$('recover-operation').onclick=run(recover);d.querySelectorAll('[data-panel]').forEach(b=>b.onclick=run(async()=>{if(stopped||b.hidden)return;await openPanel(b.dataset.panel,b.dataset.dispatchView);}));}catch(e){notice(e.message,true);}}
function run(fn){return async e=>{e?.preventDefault();try{if(stopped)throw new Error('请重新登录');await fn(e);}catch(error){notice(error.message,true);}};}
function required(id,label){const v=$(id).value;if(!v.trim())throw new Error('请填写'+label);return v.trim();}
function literal(id,label){const v=$(id).value;if(!v||v!==v.trim())throw new Error('请填写'+label+'，标识不可含首尾空格');return v;}
function safeId(value){if(!/^[1-9][0-9]*$/.test(String(value))||!Number.isSafeInteger(Number(value)))throw new Error('对象编号格式或精度不支持，请联系管理员；不会修改该编号');return Number(value);}
function decimal(value,precision){const pattern=new RegExp('^(?:0|[1-9][0-9]*)(?:\\.[0-9]{1,'+precision+'})?$');if(!pattern.test(value)||!/[1-9]/.test(value))throw new Error('请输入正数金额，最多'+precision+'位小数，不接受科学计数或负数');return value;}
function applyPermissions(){if(!actor.permissions.includes('dispatch.use_console'))closeDispatchDetail(false);d.querySelectorAll('[data-permission]').forEach(n=>{n.hidden=!n.dataset.permission.split(' ').some(p=>actor.permissions.includes(p));if(n.hidden&&$('panel-'+n.dataset.panel)&&!$('panel-'+n.dataset.panel).hidden){$('panel-'+n.dataset.panel).hidden=true;$('panel-home').hidden=false;}});$('permission-summary').textContent=actor.permissions.map(p=>permissionNames[p]||p).join(' · ');$('actor-name').textContent=actor.display_name;const select=$('diamond-direction'),current=select.value,allowed=['credit','debit'].filter(v=>actor.permissions.includes('staff_console.'+(v==='credit'?'credit_boss':'debit_boss')));if([...select.options].map(n=>n.value).join()!==allowed.join()){select.replaceChildren(...allowed.map(v=>new root.Option(v==='credit'?'加钻':'扣钻',v)));if(allowed.includes(current))select.value=current;else {diamondEvidence=null;$('diamond-evidence').replaceChildren();}}financeRequirements();adjustmentControls();}
function allow(permission){if(!actor?.permissions.includes(permission))throw new Error('缺少该操作权限');}
async function identity(permission){if(stopped||!actor)throw new Error('请重新登录');const before=String(actor.id),m=await api('me/');if(String(m.id)!==before||!m.permissions.includes('staff_console.access_console')){stop('账号已切换或停用，旧页面禁止继续操作');throw new Error('账号已变更');}actor=m;applyPermissions();allow(permission);}
const storageKey=()=> 'staff-operation-'+d.body.dataset.actor;
let pending=null,writing=false;
const validUUID=value=>typeof value==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
function restorePending(){const damaged=()=>{pending={corrupt:true,actor_id:String(actor.id),action:'本地操作记录损坏',operation_id:''};notice('本地操作记录损坏，已停止新的写操作，请联系管理员核查原操作；不会更换新键。',true);};try{const raw=root.sessionStorage.getItem(storageKey());if(raw===null)return;const p=JSON.parse(raw);if(!p||p.actor_id!==String(actor.id)||!validUUID(p.operation_id)||typeof p.action!=='string'){damaged();return;}pending=p;}catch(_){damaged();}}

function pendingControls(){fineControls();totalRecoveryControls();targetedPendingControls();renewalRecoveryControls();detailRecoveryControls();adjustmentControls();const box=$('operation-pending');if(box){box.hidden=!pending;$('operation-label').textContent=pending?pending.action+' · '+pending.operation_id+(pending.action===totalAction?' · 原单 '+pending.root_order_no+' · 最终续单 '+pending.payload?.target_hours+' 小时':''):'';}d.querySelectorAll('[data-operation-form] fieldset').forEach(n=>n.disabled=stopped||writing||!!pending||sharedDispatchBlocked()||n.dataset.protected==='true'||(n.closest("#replace-form")&&!replaceOrder?.can_replace));totalFormControls();customControls();}
function savePending(value){if(value)root.sessionStorage.setItem(storageKey(),JSON.stringify(value));else root.sessionStorage.removeItem(storageKey());pending=value;pendingControls();dispatchControls();}
async function operate(action,path,payload,permission,legacy=false,context=null){if(writing||customBlocked()||pending||dispatchSending||dispatchCtl?.current())throw new Error('原操作正在处理或结果未知，请先查询原操作');writing=true;let verifying=false;pendingControls();try{await identity(permission);const operation_id=root.crypto.randomUUID();savePending({operation_id,actor_id:String(actor.id),action,...(action==='dispatch.cancel_order'?{order_no:context.order_no}:{}),...(action==='fine_player'?{fine:context}:{})});const result=await api(path,{...payload,operation_id},legacy);if(!result||typeof result!=='object'||Array.isArray(result)||['pending','unknown','running','processing'].includes(result.status))throw new Error('操作回包不完整，结果未知');if(result?.operation_id&&result.operation_id!==operation_id)throw new Error('操作号不一致，结果未知');if(action.startsWith('players.'))removalResult(result);if(action==='fine_player')fineResult(result,operation_id);if(action==='dispatch.create_customer')customerResult(result);if(action==='dispatch.cancel_order'){verifying=true;await verifyDispatchCancellation(result,context.order_no);}savePending(null);return result;}catch(e){if(pending&&!verifying&&!stopped&&[400,404,409,422].includes(e.status))savePending(null);if(pending&&(!e.status||verifying))throw new Error('操作结果未知。已保留原操作号，请查询原操作，不要重新提交。');throw e;}finally{writing=false;pendingControls();dispatchControls();}}
async function recover(){if(pending?.action==='fine_player')return recoverFine();if(pending?.action===totalAction)return recoverTotal();if(pending?.action==='dispatch.adjust_renewal')return recoverAdjustment();if(pending?.action==='dispatch.renew_order')return recoverRenewal(false);if(isTargetedPending())return recoverTargeted();if(!pending)throw new Error('没有待确认操作');if(pending.corrupt)throw new Error('本地操作号损坏，请联系管理员核实，不会自动更换或重发');const p=pending;if(['dispatch.create_customer','dispatch.cancel_order'].includes(p.action)&&writing)throw new Error('原操作正在处理，请等待后查询');await identity('staff_console.access_console');const result=await api('operations/'+encodeURIComponent(p.operation_id)+'/');if(['dispatch.create_customer','dispatch.cancel_order'].includes(p.action)&&pending!==p)throw new Error('原客户查询已过期，忽略迟到结果');if(result.operation_id!==p.operation_id&&result.id!==p.operation_id)throw new Error('原操作回包缺少匹配操作号，仍保留待确认');if(result.actor_id!=null&&String(result.actor_id)!==String(actor.id))throw new Error('原操作归属不匹配');if(result.success===true||['succeeded','success'].includes(result.status)){if(p.action==='dispatch.cancel_order'){allow('dispatch.use_console');if(String(result.actor_id)!==p.actor_id||typeof p.order_no!=='string'||!p.order_no)throw new Error('原取消操作归属或订单号不匹配，请人工核查');await verifyDispatchCancellation(result.result,p.order_no);if(pending!==p)throw new Error('原取消查询已过期');savePending(null);notice('取消已核实：'+p.order_no+'。仅取消订单，不自动退款；线下款另行处理');}else if(p.action==='dispatch.create_customer'){if(String(result.actor_id)!==p.actor_id)throw new Error('原客户操作归属不匹配');const c=customerResult(result.result);savePending(null);customerComplete(c);}else {if(p.action.startsWith('players.'))removalResult(result);savePending(null);notice('已核实原操作回执（请核对逐人结果）：'+jsonText(result.result??result));}}else if(['failed','rejected'].includes(result.status)){savePending(null);notice('原操作未执行：'+(result.message||result.status),true);}else throw new Error('原操作仍待确认，请稍后查询；不会再次发送POST');}
const searchGeneration={};
async function searchOptions(path,inputId,selectId,label,page=1){const gen=(searchGeneration[selectId]||0)+1;searchGeneration[selectId]=gen;const query=$(inputId).value;const result=await api(path+'?q='+encodeURIComponent(query)+'&page='+page);if(gen!==searchGeneration[selectId]||$(inputId).value!==query)return;const sel=$(selectId);sel.replaceChildren(new root.Option(result.results.length?'请选择':'没有符合条件的数据',''));result.results.forEach(row=>sel.append(new root.Option(label(row),String(row.id))));let box=$(selectId+'-pager');if(!box){box=d.createElement('div');box.id=selectId+'-pager';box.className='pager';sel.closest('label').after(box);}pager(box.id,result,p=>searchOptions(path,inputId,selectId,label,p));}
let diamondEvidence=null,evidenceGeneration=0,evidenceUploading=false;
function financeRequirements(){const required=$('diamond-direction').value==='credit';['external-receipt','service-order'].forEach(id=>$(id).required=required);}
function installFinance(){
 $('diamond-form').dataset.operationForm='true';
 const direction=$('diamond-direction');direction.replaceChildren();if(actor.permissions.includes('staff_console.credit_boss'))direction.append(new root.Option('加钻','credit'));if(actor.permissions.includes('staff_console.debit_boss'))direction.append(new root.Option('扣钻','debit'));
 direction.onchange=()=>{financeRequirements();evidenceGeneration++;diamondEvidence=null;$('diamond-file').value='';$('diamond-evidence').replaceChildren();};financeRequirements();$('diamond-file').onchange=()=>{evidenceGeneration++;diamondEvidence=null;$('diamond-evidence').replaceChildren();};
 $('boss-search').onclick=run(()=>searchOptions('finance/bosses/','boss-query','boss-id',b=>b.nickname+' · '+b.diamonds+' 钻石 · #'+b.id));
 $('diamond-upload').onclick=run(async()=>{if(evidenceUploading)return;if(writing||pending)throw new Error('原操作待核实，暂不能上传');const action=direction.value==='credit'?'credit_boss':'debit_boss',mine=++evidenceGeneration;const file=$('diamond-file').files[0];if(!file||!['image/jpeg','image/png','image/webp'].includes(file.type))throw new Error('请选择JPEG、PNG或WebP图片');if(file.size>10*1024*1024)throw new Error('图片不能超过10MB');evidenceUploading=true;$('diamond-upload').disabled=true;try{await identity('staff_console.'+action);const form=new root.FormData();form.append('file',file);form.append('purpose',action);const result=await api('evidence/',form);if(mine!==evidenceGeneration||direction.value!==(action==='credit_boss'?'credit':'debit')){notice('图片选择已变化，旧上传不作为当前凭证；请上传当前图片。',true);return;}if(!validUUID(result.id)||result.file_url!=='/staff/api/evidence/'+result.id+'/file/')throw new Error('图片地址不是匹配的已认证私有地址');diamondEvidence={...result,action};const link=privateLink(result.file_url,'已上传，查看私有截图');$('diamond-evidence').replaceChildren(link);}catch(e){diamondEvidence=null;$('diamond-evidence').textContent='上传结果未确认，请重新选择图片上传；尚未提交资金操作';throw e;}finally{evidenceUploading=false;$('diamond-upload').disabled=false;}});
 $('diamond-form').onsubmit=run(async()=>{const action=direction.value==='credit'?'credit_boss':'debit_boss';allow('staff_console.'+action);const boss=literal('boss-id','老板档案'),amount=decimal($('diamonds-amount').value,1),reason=required('diamonds-reason','原因'),external_receipt_no=direction.value==='debit'&&!$('external-receipt').value?'':literal('external-receipt','外部收款交易单号'),order_no=direction.value==='debit'&&!$('service-order').value?'':literal('service-order','小程序服务订单号');if(evidenceUploading||((direction.value==='credit'||$('diamond-file').files.length||diamondEvidence)&&(!diamondEvidence||diamondEvidence.action!==action)))throw new Error('请先上传该动作的截图凭证，或取消所选截图');if(!root.confirm('确认'+(action==='credit_boss'?'加钻':'扣钻')+' '+amount+' 钻石？老板档案 #'+boss+'；订单 '+order_no+'；交易 '+external_receipt_no))return;const result=await operate(action,'finance/boss-adjustments/',{boss_profile_id:safeId(boss),direction:direction.value,diamonds:amount,reason,evidence_ids:diamondEvidence?[diamondEvidence.id]:[],external_receipt_no,order_no},'staff_console.'+action);diamondEvidence=null;$('diamond-file').value='';$('diamond-evidence').replaceChildren();notice('钻石调整已完成，余额 '+result.balance_after_diamonds+' 钻石；操作号 '+result.operation_id);});
}
const finePlayerNames=new Map();let fineSending=false,fineRecovering=false;
function fineControls(){
 const button=$('fine-submit');if(!button)return;
 let valid=false;try{safeId(literal('fine-player','陪玩'));decimal($('fish-amount').value,2);required('fine-reason','罚款原因');valid=true;}catch(_){}
 button.disabled=stopped||fineSending||fineRecovering||writing||!!pending||sharedDispatchBlocked()||!valid||!actor?.permissions.includes('staff_console.fine_player');
 button.textContent=fineSending?'扣除中…':pending?.action==='fine_player'?'结果待确认，请查询原操作':'核对并确认罚款';
 $('fine-form').setAttribute('aria-busy',String(fineSending||fineRecovering));$('fine-search').disabled=$('fine-query').disabled=stopped||fineSending||fineRecovering||writing||!!pending||sharedDispatchBlocked();
 const unresolved=pending?.action==='fine_player',recoverButton=$('fine-recover');recoverButton.hidden=!unresolved;recoverButton.disabled=stopped||fineSending||fineRecovering||writing;recoverButton.textContent=fineRecovering?'查询中…':'查询原扣款结果';
 if(unresolved&&!fineSending&&!fineRecovering&&$('fine-feedback').dataset.state!=='unknown')fineFeedback('结果待确认。操作号 '+pending.operation_id+'；请查询原扣款结果，不要重新提交。',true,'unknown');
}
function fineFeedback(message,error=false,state=''){const box=$('fine-feedback');box.textContent=message;box.className=error?'error':'notice';box.hidden=false;box.dataset.state=state;}
function fineResult(result,operation_id){
 const balance=value=>typeof value==='string'&&/^(?:0|[1-9][0-9]*)\.[0-9]{2}$/.test(value);
 if(!result||result.operation_id!==operation_id||!Number.isSafeInteger(result.adjustment_id)||result.adjustment_id<1||!result.after||Array.isArray(result.after)||!balance(result.after.available_balance)||!balance(result.after.debt_balance))throw new Error('罚款回包缺少可核实的结果或余额，仍待确认');
 return result;
}
function fineComplete(result,context){
 searchGeneration['fine-player']=(searchGeneration['fine-player']||0)+1;
 const name=context.player_name,after=result.after,message='罚款已完成：'+name+'（#'+context.player_id+'），本次罚款 '+context.fish_amount+' 鱼干；扣后可用 '+after.available_balance+' 鱼干，当前欠款 '+after.debt_balance+' 鱼干。操作号 '+result.operation_id+'。余额不足部分记为欠款，不扣待审核工资。';
 let option=[...$('fine-player').options].find(n=>n.value===String(context.player_id));if(!option){option=new root.Option('',String(context.player_id));$('fine-player').append(option);}option.textContent=name+' · 可用 '+after.available_balance+' 鱼干 · 欠款 '+after.debt_balance+' 鱼干';finePlayerNames.set(String(context.player_id),name);if(!$('fine-player').value)$('fine-player').value=String(context.player_id);
 ['fish-amount','fine-reason','fine-order'].forEach(id=>$(id).value='');fineFeedback(message,false,'success');notice(message);fineControls();$('fine-feedback').focus();
}
async function recoverFine(){
 if(fineSending||fineRecovering||writing)throw new Error('原扣款正在处理，请等待后查询');const p=pending,generation=epoch;if(!p||p.action!=='fine_player'||p.corrupt)throw new Error('没有可查询的原罚款操作');fineRecovering=true;fineFeedback('正在查询原扣款结果，不会再次发送扣款。',false,'querying');fineControls();
 try{await identity('staff_console.access_console');const result=await api('operations/'+encodeURIComponent(p.operation_id)+'/');if(stopped||epoch!==generation||pending!==p)throw new Error('原扣款查询已过期');
  if(result.operation_id!==p.operation_id||result.id!==p.operation_id||String(result.actor_id)!==p.actor_id||result.action!=='finance.fine_player'||result.target_type!=='Player'||result.status!=='succeeded')throw new Error('原罚款操作号、归属或状态不匹配');
  const player_id=safeId(result.payload?.player_id),fish_amount=decimal(result.payload?.fish_amount,2);if(String(result.target_id)!==String(player_id)||(p.fine&&(p.fine.player_id!==player_id||p.fine.fish_amount!==fish_amount)))throw new Error('原罚款对象或数量不匹配');
  const context={player_id,fish_amount,player_name:p.fine?.player_name||finePlayerNames.get(String(player_id))||'陪玩 #'+player_id},receipt=fineResult({...result.result,operation_id:p.operation_id},p.operation_id);savePending(null);fineComplete(receipt,context);
 }catch(e){fineFeedback('结果待确认。'+e.message+'；仍保留原操作号 '+p.operation_id+'，不要重新提交。',true,'unknown');throw e;}finally{fineRecovering=false;fineControls();}
}
function installFines(){
 $('fine-search').onclick=run(()=>searchOptions('finance/players/','fine-query','fine-player',p=>{finePlayerNames.set(String(p.id),p.name);return p.name+' · 可用 '+p.available_fish+' 鱼干 · 欠款 '+p.debt_fish+' 鱼干';}));
 $('fine-form').oninput=fineControls;$('fine-form').onchange=fineControls;$('fine-recover').onclick=run(recoverFine);fineControls();
 $('fine-form').onsubmit=run(async()=>{
  if(fineSending||pending?.action==='fine_player')return;
  try{const player_id=safeId(literal('fine-player','陪玩')),fish_amount=decimal($('fish-amount').value,2),reason=required('fine-reason','罚款原因'),order_no=$('fine-order').value;if(order_no&&order_no!==order_no.trim())throw new Error('订单号不可含首尾空格');if(!root.confirm('确认对陪玩 #'+player_id+' 罚款 '+fish_amount+' 鱼干？不足部分成为欠款，不扣待审核工资。'))return;
   const context={player_id,player_name:finePlayerNames.get(String(player_id))||'陪玩 #'+player_id,fish_amount};searchGeneration['fine-player']=(searchGeneration['fine-player']||0)+1;fineSending=true;fineFeedback('正在对 '+context.player_name+' 罚款 '+fish_amount+' 鱼干，请等待，勿重复点击。');fineControls();
   const r=await operate('fine_player','finance/player-fines/',{player_id,fish_amount,reason,order_no,evidence_ids:[]},'staff_console.fine_player',false,context);fineComplete(r,context);
  }catch(e){const message=pending?.action==='fine_player'?'鱼干罚款结果待确认。操作号 '+pending.operation_id+'；请查询原扣款结果，不要重新提交。':'鱼干罚款本次未完成：'+e.message;fineFeedback(message,true,pending?.action==='fine_player'?'unknown':'error');notice(message,true);}finally{fineSending=false;fineControls();}
 });
}
function jsonText(value){return JSON.stringify(value,(key,v)=> /password|secret|token/i.test(key)?undefined:v,2);}
function pager(id,data,load){const box=$(id);box.replaceChildren();const prev=text('button','上一页'),next=text('button','下一页');prev.disabled=data.page<=1;next.disabled=data.page>=data.pages;prev.onclick=run(()=>load(data.page-1));next.onclick=run(()=>load(data.page+1));box.append(prev,text('span',data.page+' / '+data.pages+' 页'),next);}
/* Review presentation only: list DTO allowlist, no extra requests. */
function reviewValue(value,depth=0){
 if(value===undefined)return '未提供';if(value===null)return '未提供（空值）';if(value==='')return '空白（未填写）';
 if(typeof value==='boolean')return value?'是':'否';
 if(Array.isArray(value))return depth<3?(value.length?value.map(v=>reviewValue(v,depth+1)).join('、'):'空列表'):'未支持的结构化值';
 if(typeof value==='string'||(typeof value==='number'&&Number.isFinite(value)))return String(value);
 return '未支持的结构化值';
}
function reviewTime(value){
 if(value===null||value===undefined||value==='')return reviewValue(value);
 return typeof value==='string'&&/^\d{4}-\d{2}-\d{2}T/.test(value)&&Number.isFinite(new root.Date(value).getTime())?orderTime(value):'时间格式异常';
}
function reviewMedia(value){
 if(value===null||value===undefined||value==='')return text('span',reviewValue(value));
 const denied=()=>text('span','链接未开放：地址格式或来源不受支持');
 if(typeof value!=='string'||value!==value.trim()||/[\\\s%?#]/.test(value)||value.startsWith('//'))return denied();
 try{
  const url=new root.URL(value,root.location.origin),pattern=/^\/media\/player-audio\/[A-Za-z0-9_-]+\.(mp3|m4a|aac|wav)$/;
  if(url.origin!==root.location.origin||!['https:','http:'].includes(url.protocol)||url.username||url.password||
   !pattern.test(url.pathname)||
   ![url.pathname,url.origin+url.pathname].includes(value))return denied();
  const link=text('a','打开语音');link.href=value;link.target='_blank';link.rel='noopener noreferrer';link.referrerPolicy='no-referrer';link.className='review-media-link';return link;
 }catch(_){return denied();}
}
function reviewFields(title,rows,empty='空白（未填写）'){
 const section=text('section','');section.className='review-section';section.append(text('h3',title));
 const list=text('dl','');list.className='review-fields';
 rows.forEach(([label,value,kind])=>{const item=text('div',''),content=text('dd','');if(label==='个人简介')item.className='review-wide';content.append(value===''?text('span',empty):kind==='audio'?reviewMedia(value):text('span',reviewValue(value)));item.append(text('dt',label),content);list.append(item);});section.append(list);return section;
}
function renderReview(panel,row){
 const card=text('article','');card.className='review-card';card.append(text('h2','申请 #'+reviewValue(row.id)+' · '+reviewValue(row.name)));
 if(panel==='applications'){
  card.append(reviewFields('申请信息',[
   ['申请类型','陪玩师身份申请'],['申请编号',row.id],['陪玩昵称',row.name],['申请陪玩类型',row.type_name],
   ['真实姓名（脱敏）',row.masked_real_name],['审核状态',row.status==='pending'?'待审核':row.status],['提交时间（北京时间）',reviewTime(row.submitted_at)]
  ]),reviewFields('个人介绍',[
   ['个人简介',row.bio],['语音标题',row.audio_intro_title],['自我介绍语音',row.audio_intro_url,'audio']
  ]));
 }else {
  card.append(reviewFields('申请信息',[
   ['申请类型','陪玩资料变更'],['申请编号',row.id],['陪玩昵称',row.name],['陪玩编号',row.player_id],
   ['审核状态',row.status==='pending'?'待审核':row.status],['提交时间（北京时间）',reviewTime(row.submitted_at)]
  ]));
  const note=text('p','原资料未提供，无法判断具体变更项；批准后空白项也会更新。');note.className='review-context';card.append(note);
  card.append(reviewFields('本次提交资料',[
   ['个人简介',row.bio],['语音标题',row.audio_intro_title],['自我介绍语音',row.audio_intro_url,'audio']
  ],'空白（提交为空）'));
 }
 return card;
}
/* End review presentation. */
const listGeneration={};
async function loadReview(panel,page=1){const path=panel==='applications'?'applications':'profile-updates',permission='staff_console.'+(panel==='applications'?'review_applications':'review_updates');allow(permission);const gen=(listGeneration[panel]||0)+1;listGeneration[panel]=gen;const data=await api('operations/'+path+'/?page='+page);if(gen!==listGeneration[panel])return;const box=$(panel+'-rows');box.replaceChildren();data.results.forEach(row=>{const card=renderReview(panel,row);const form=d.createElement('form');form.dataset.operationForm='true';const fieldset=d.createElement('fieldset'),label=text('label','审核依据 / 驳回原因'),reason=d.createElement('textarea');reason.required=true;reason.maxLength=500;label.append(reason);fieldset.append(label);['approve','reject'].forEach(decision=>{const b=text('button',decision==='approve'?'批准':'驳回');b.type='button';b.dataset.decision=decision;b.onclick=run(async()=>{const why=reason.value.trim();if(!why)throw new Error('请填写审核原因');if(!root.confirm('确认'+(decision==='approve'?'批准':'驳回')+'申请 #'+row.id+'？'))return;await operate(panel==='applications'?'review_applications':'review_updates','operations/'+path+'/'+encodeURIComponent(row.id)+'/review/',{decision,reason:why},permission);notice('审核已完成：申请 #'+row.id);await loadReview(panel,page);});fieldset.append(b);});form.append(fieldset);card.append(form);box.append(card);});if(!data.results.length)box.append(text('p','当前没有待审核申请'));pager(panel+'-pager',data,p=>loadReview(panel,p));pendingControls();}
function installReviews(){['applications','updates'].forEach(panel=>$(panel+'-refresh').onclick=run(()=>loadReview(panel)));}
let panelGeneration=0;
async function openPanel(panel,dispatchView='create'){
 closeDispatchDetail(false);discardPickerRequests();
 const generation=++panelGeneration,history=dispatchView==='orders';
 d.querySelectorAll('main > section.panel').forEach(n=>n.hidden=n.id!=='panel-'+panel);
 d.querySelectorAll('[data-panel]').forEach(n=>{
  const selected=n.dataset.panel===panel&&(panel!=='dispatch'||(n.dataset.dispatchView==='orders')===history);
  if(selected)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current');
 });
 if(['applications','updates'].includes(panel))await loadReview(panel);
 if(panel==='dispatch'){
  $('create').hidden=history;$('orders').hidden=!history;
  if(!history)await loadDispatch();
  if(generation===panelGeneration)await loadDispatchOrders();
 }
 if(panel==='accounts')await loadAccounts();if(panel==='audit')await loadAudit();
}
let replaceOrder=null,replaceGeneration=0;
async function loadReplace(){allow('staff_console.replace_roster');const number=literal('replace-order','订单号'),gen=++replaceGeneration;replaceOrder=null;pendingControls();const result=await api('operations/orders/'+encodeURIComponent(number)+'/');if(gen!==replaceGeneration)return;if(result.order_no!==number)throw new Error('订单回包不匹配，请重新查询');replaceOrder=result;$('replace-detail').replaceChildren(text('h2',result.order_no+' · '+result.status),text('p','服务人数 '+result.required_players+' 人'),text('p',result.blocked_reason||'可以申请换人，最终资格由服务端校验'),text('pre',jsonText(result.players)));$('outgoing-member').replaceChildren(new root.Option('请选择原成员',''));result.players.forEach(m=>$('outgoing-member').append(new root.Option(m.name+' · '+m.type_name+' · 名额 #'+m.member_id,String(m.member_id))));pendingControls();}
function installReplace(){
 $('load-replace-order').onclick=run(loadReplace);$('replace-order').oninput=()=>{replaceGeneration++;replaceOrder=null;pendingControls();};
 $('replacement-search').onclick=run(()=>searchOptions('operations/players/','replacement-query','incoming-player',p=>p.name+' · '+p.type_name+' · '+p.status));
 $('replace-form').onsubmit=run(async()=>{if(!replaceOrder?.can_replace||replaceOrder.order_no!==$('replace-order').value)throw new Error('该订单当前不可换人，请先重新查询');const outgoing_member_id=safeId(literal('outgoing-member','换出成员')),incoming_player_id=safeId(literal('incoming-player','接替陪玩')),reason=required('replace-reason','换人原因');if(!root.confirm('确认订单 '+replaceOrder.order_no+' 更换名额 #'+outgoing_member_id+'，接替陪玩 #'+incoming_player_id+'？不会自动罚款。'))return;const order=replaceOrder.order_no;const result=await operate('replace_roster','operations/orders/'+encodeURIComponent(order)+'/replace/',{outgoing_member_id,incoming_player_id,reason},'staff_console.replace_roster');notice('换人已完成：'+jsonText(result));await loadReplace();});
}
  function submissionController(io) {
    let pending = io.load() || null;
    let busy = false;
    const clear = () => { io.save(null); pending = null; };
    async function check() {
      if (!pending) throw new Error('没有待查询请求');
      const result = await io.query(pending.request_key);
      if (!result || typeof result.order_no !== 'string' || !result.order_no) throw new Error('订单结果格式异常，请保留原请求查询');
      clear(); return result;
    }
    async function submit(payload) {
      if (busy) throw new Error('正在处理，请勿重复点击');
      if (pending && JSON.stringify(pending) !== JSON.stringify(payload)) throw new Error('原请求尚未核实，不能创建新单');
      busy = true;
      try {
        // Persist before dispatch; on timeout only query/retry this exact intent.
        if (!pending) { io.save(payload); pending = payload; }
        let failure;
        try { await io.send(pending); } catch (error) { failure = error; }
        try { return await check(); } catch (error) {
          if (failure && [400, 409, 422].includes(failure.status) && error.status === 404) { clear(); throw failure; }
          throw new Error('发单结果待确认。请查询原请求，不要重新录单。');
        }
      } finally { busy = false; }
    }
    return { submit, check, retry: () => submit(pending), current: () => pending, busy: () => busy };
  }

let dispatchCtl=null,dispatchLoaded=false,selectedCustomer=null,packages=[],quoted=null,quoteBody='',quoteGeneration=0,customerGeneration=0,dispatchSending=false;
const dispatchAPI=(path,body)=>api('dispatch/'+path,body,true);
function pickerEditable(){return !stopped&&!customBlocked()&&!writing&&!pending&&!dispatchSending&&!dispatchCtl?.current()&&!$('entry-fields').disabled&&actor?.permissions.includes('dispatch.use_console');}
function closePicker(input,results){const state=$(input==='customer-search'?'customer-state':'target-player-state');if($(results).getAttribute('aria-busy')==='true'&&state)state.textContent='搜索已收起；可重新输入或搜索';$(results).replaceChildren();$(results).hidden=true;$(results).setAttribute('aria-busy','false');$(input).setAttribute('aria-expanded','false');$(input).removeAttribute('aria-activedescendant');}
function pickerOption(input,gen,index,label){const b=text('button',label);b.type='button';b.id=input+'-option-'+gen+'-'+index;b.setAttribute('role','option');b.setAttribute('aria-selected','false');b.tabIndex=-1;return b;}
function installPickerKeyboard(inputId,resultsId,search,dismiss){
 const input=$(inputId),box=$(resultsId);
 input.setAttribute('role','combobox');input.setAttribute('aria-autocomplete','list');input.setAttribute('aria-controls',resultsId);input.setAttribute('aria-expanded','false');input.setAttribute('aria-label',inputId==='customer-search'?'搜索并选择老板':'搜索并选择专属陪玩');box.setAttribute('role','listbox');box.setAttribute('aria-label',inputId==='customer-search'?'老板候选':'陪玩候选');
 input.addEventListener('compositionstart',()=>{input.dataset.composing='true';input.oninput?.();});
 input.addEventListener('compositionend',()=>{input.dataset.composing='false';input.oninput?.();});
 input.onkeydown=e=>{
  if(!pickerEditable()||e.isComposing||e.keyCode===229||input.dataset.composing==='true')return;
  if(e.key==='Escape'){e.preventDefault();dismiss();return;}
  const options=box.hidden?[]:[...box.querySelectorAll('button[role="option"]')],active=options.findIndex(n=>n.id===input.getAttribute('aria-activedescendant'));
  if(['ArrowDown','ArrowUp'].includes(e.key)&&options.length){
   e.preventDefault();const index=(active+(e.key==='ArrowDown'?1:active<0?0:-1)+options.length)%options.length;
   options.forEach((n,i)=>n.setAttribute('aria-selected',String(i===index)));input.setAttribute('aria-activedescendant',options[index].id);options[index].scrollIntoView?.({block:'nearest'});return;
  }
  if(e.key==='Enter'){e.preventDefault();if(active>=0)options[active].click();else run(search)();}
 };
}
function discardPickerRequests(){discardCustomPlayers();customerGeneration++;targetedGeneration++;root.clearTimeout(targetSearchTimer);closePicker('customer-search','customer-results');closePicker('target-player-query','target-player-results');$('target-player-pager').hidden=true;}
function dispatchControls(){const locked=customBlocked()||stopped||!!dispatchCtl?.current()||dispatchSending||writing||!!pending||sharedDispatchBlocked();if(locked)discardPickerRequests();$('entry-fields').disabled=locked;$('receipt-note').disabled=$('received').disabled=locked;$('publish').disabled=locked||!quoted||!$('received').checked||!$('receipt-note').value.trim();$('pending').hidden=!dispatchCtl?.current();$('check-submission').disabled=dispatchSending;pendingControls();}
/* Validate server DTO conservation only; never re-price or derive commission. */
function validateCatalogQuote(q,body){
 const object=v=>v&&typeof v==='object'&&!Array.isArray(v),named=v=>typeof v==='string'&&!!v.trim(),id=v=>Number.isSafeInteger(v)&&v>0;
 const invalid=()=>{throw new Error('商品规格或名额结算预览不完整，请重新核价并核对预计工资');};
 if(!object(q)||!named(q.quote_version)||!Number.isSafeInteger(q.required_players)||q.required_players<1)invalid();
 amountCents(q.total_amount_yuan);
 if(q.settlement_preview_applicability==='not_applicable'){
  if(q.settlement_preview!==undefined||q.purchase_summary!==undefined)invalid();
  return;
 }
 if(q.settlement_preview_applicability!==undefined||!object(q.purchase_summary)||!named(q.purchase_summary.package_name)||typeof q.purchase_summary.spec_name!=='string'||body.spec_id!==null&&!named(q.purchase_summary.spec_name))invalid();
 const p=q.settlement_preview;
 if(!object(p)||p.schema_version!=='staff-catalog-commission-v1'||p.policy!=='product-spec-v1'||!Array.isArray(p.slots)||p.slots.length!==q.required_players||!named(p.allocation_note))invalid();
 const totals=[p.gross_fish,p.commission_fish,p.net_fish].map(v=>amountCents(v)),sums=[0n,0n,0n];
 if(totals[0]!==totals[1]+totals[2])invalid();
 p.slots.forEach((s,i)=>{
  if(!object(s)||s.slot_index!==i+1||!id(s.package_id)||(s.spec_id!==null&&!id(s.spec_id))||typeof s.spec_name!=='string'||s.spec_id!==null&&!named(s.spec_name)||(s.player_id!==null&&!id(s.player_id))||!named(s.player_name))invalid();
  const rate=amountCents(s.commission_rate);if(rate>10000n)invalid();
  const values=[s.gross_fish,s.commission_fish,s.net_fish].map(v=>amountCents(v));if(values[0]!==values[1]+values[2])invalid();values.forEach((v,k)=>sums[k]+=v);
 });
 if(totals.some((v,k)=>v!==sums[k]))invalid();
}
function renderCatalogSettlement(q){
 if(q.settlement_preview_applicability==='not_applicable'){$('settlement-preview').replaceChildren(text('p','本商品沿用原结算规则，不适用普通商品名额工资预览。'));$('settlement-preview').hidden=false;return;}
 const purchase=q.purchase_summary,preview=q.settlement_preview,list=text('ul','');
 preview.slots.forEach(s=>{const row=text('li','名额 '+s.slot_index+' · '+s.player_name+' · 规格：'+(s.spec_name||'默认规格')+' · 费率 '+s.commission_rate+'% · 分配 '+s.gross_fish+' 鱼干 · 平台抽成 '+s.commission_fish+' 鱼干 · 预计应得 '+s.net_fish+' 鱼干');row.dataset.settlementSlot=String(s.slot_index);list.append(row);});
 const total=text('p','整单分配 '+preview.gross_fish+' 鱼干 · 平台抽成 '+preview.commission_fish+' 鱼干 · 预计应得合计 '+preview.net_fish+' 鱼干');total.dataset.settlementTotal='true';
 const note=text('p',preview.allocation_note);note.className='hint';
 $('settlement-preview').replaceChildren(text('p','商品：'+purchase.package_name+' · 规格：'+(purchase.spec_name||'默认规格')),text('p','名额预计工资（尚未发放）'),list,total,note);$('settlement-preview').hidden=false;
}
function invalidateQuote(){quoteGeneration++;quoted=null;quoteBody='';if(customMode())$('quote').disabled=false;$('settlement-preview').replaceChildren();$('settlement-preview').hidden=true;$('amount').textContent='未核价';$('quote-summary').textContent='内容有变化，请重新核价';$('received').checked=false;dispatchControls();}
function customerResult(result){const c=result?.body??result;if(!c||!Number.isSafeInteger(c.id)||c.id<=0||c.ref!=='customer:'+c.id||typeof c.nickname!=='string'||!c.nickname.trim())throw new Error('客户结果格式异常，仍保留原操作号待核实');return c;}
function customerComplete(c){chooseCustomer(c);notice('客户档案已创建 #'+c.id);}
function chooseCustomer(c){selectedCustomer=c;customerGeneration++;$('selected-customer').hidden=false;$('selected-customer').textContent=c.nickname+' · '+(c.id?'客户编号 '+c.id:'已有小程序账号')+' · '+(c.bound?'已绑定':'未绑定；不会自动显示到同名小程序账号');$('change-customer').hidden=false;closePicker('customer-search','customer-results');$('new-customer').hidden=true;invalidateQuote();}
function clearCustomer(){customerGeneration++;selectedCustomer=null;$('selected-customer').hidden=true;$('change-customer').hidden=true;closePicker('customer-search','customer-results');invalidateQuote();}
async function searchCustomers(){
 if(!pickerEditable()||$('customer-search').dataset.composing==='true')return;
 clearCustomer();const q=$('customer-search').value,gen=++customerGeneration,box=$('customer-results');
 if(!q.trim()){$('customer-state').textContent='输入老板昵称或备注后搜索';return;}
 $('customer-state').textContent='搜索中…';box.setAttribute('aria-busy','true');
 const current=()=>gen===customerGeneration&&q===$('customer-search').value&&pickerEditable();
 try{
  const result=await dispatchAPI('customers/?q='+encodeURIComponent(q));if(!current())return;
  box.hidden=!result.results.length;$('customer-search').setAttribute('aria-expanded',String(!box.hidden));
  result.results.forEach((c,i)=>{const b=pickerOption('customer-search',gen,i,c.nickname+' · '+(c.id?'#'+c.id:'小程序账号')+' · '+(c.bound?'已绑定':'未绑定')+' · '+(c.note||'无内部备注'));b.onclick=()=>{if(current()&&!box.hidden)chooseCustomer(c);};box.append(b);});
  $('customer-state').textContent=result.results.length?'请选择老板；同名请核对编号和备注':'没有找到，可新增老板档案。';
 }catch(e){if(current())$('customer-state').textContent='搜索失败：'+e.message+'；请重试';}
 finally{if(gen===customerGeneration)box.setAttribute('aria-busy','false');}
}
function dispatchPayload(){if(targetedMode())return targetedPayload();if(!selectedCustomer)throw new Error('请先搜索并选择老板');const p=packages.find(p=>String(p.id)===$('package').value);if(!p)throw new Error('请选择商品');const h=$('hours').value;if(!/^[1-9][0-9]*$/.test(h)||Number(h)>p.max_hours)throw new Error('请输入有效整数时长');const spec=$('spec').value;if(p.specs.length&&!p.specs.some(s=>String(s.id)===spec))throw new Error('请选择商品规格');return {customer_ref:selectedCustomer.ref,package_id:p.id,spec_id:spec?safeId(spec):null,hours:Number(h),game_id:$('game-id').value.trim(),boss_note:$('boss-note').value.trim()};}
function packageChange(){const p=packages.find(p=>String(p.id)===$('package').value);$('spec').replaceChildren(new root.Option(p?.specs.length?'请选择规格':'默认规格',''));if(p){p.specs.forEach(s=>$('spec').append(new root.Option(s.name+' · ¥'+s.price_yuan,String(s.id))));if(p.specs.length===1)$('spec').value=String(p.specs[0].id);$('players').textContent=p.players+' 人（由商品确定）';$('hours').max=p.max_hours;$('hours').value='1';$('hours').disabled=p.max_hours===1;$('hours-hint').textContent=p.max_hours===1?'按单收费，固定1份':'小时制商品1–24小时';}invalidateQuote();}
function dispatchComplete(r){invalidateQuote();$('receipt-note').value='';notice('派单成功：'+r.order_no+'，请勿在旧系统重复录单。');dispatchControls();}
async function loadDispatch(){allow('dispatch.use_console');if(dispatchLoaded)return;const catalog=await dispatchAPI('catalog/');packages=catalog.packages;$('package').replaceChildren(new root.Option('请选择商品',''));packages.forEach(p=>$('package').append(new root.Option(p.name+' · '+p.players+' 人',String(p.id))));dispatchLoaded=true;dispatchControls();if(dispatchCtl.current())notice('已恢复原发单请求，请查询原请求，不要重复发单',true);}
let dispatchDetailNumber=null,dispatchDetailGeneration=0,dispatchOrdersPage=1;
let detailReturnFocus=null,detailBackground=[],detailOverflow='';
function detailRecoveryControls(){
 const box=$('detail-operation-pending');if(!box)return;
 box.hidden=!pending;
 $('detail-operation-label').textContent=pending?.corrupt?'本地记录损坏，请联系管理员核查。':pending?'操作号：'+pending.operation_id+(pending.action===totalAction?' · 原单 '+pending.root_order_no+' · 最终续单 '+pending.payload?.target_hours+' 小时':''):'';
 $('detail-recover-operation').disabled=writing||!!pending?.corrupt||customBusy;
 $('detail-renewal-retry').hidden=pending?.action!=='dispatch.renew_order';
 $('detail-renewal-retry').disabled=writing||!!pending?.corrupt||customBusy;
}
function showDispatchDetail(){
 const modal=$('detail-dialog');$('detail-total-receipt').hidden=true;$('detail-total-receipt').replaceChildren();$('detail-feedback').hidden=true;$('detail-feedback').textContent='';detailRecoveryControls();
 if(modal.hidden){
  detailReturnFocus=d.activeElement;detailOverflow=d.body.style.overflow;
  detailBackground=[...d.querySelectorAll('body > header,body > main')].map(node=>({node,inert:node.getAttribute('inert')}));
  detailBackground.forEach(({node})=>node.setAttribute('inert',''));
  d.body.style.overflow='hidden';modal.hidden=false;$('close-detail').focus();
 }
}
function closeDispatchDetail(returnFocus=true){
 const modal=$('detail-dialog');if(!modal||modal.hidden)return;
 dispatchDetailGeneration++;dispatchDetailNumber=null;modal.hidden=true;$('detail-content').replaceChildren();
 detailBackground.forEach(({node,inert})=>inert===null?node.removeAttribute('inert'):node.setAttribute('inert',inert));
 detailBackground=[];d.body.style.overflow=detailOverflow;
 if(returnFocus&&!stopped){
  const target=detailReturnFocus?.isConnected&&!detailReturnFocus.closest('[hidden]')?detailReturnFocus:$('dispatch-history');
  if(target&&!target.hidden)target.focus({preventScroll:true});
 }
 detailReturnFocus=null;
}
function installDetailDialog(){
 const modal=$('detail-dialog');$('close-detail').onclick=()=>closeDispatchDetail();
 $('detail-recover-operation').onclick=run(recover);$('detail-renewal-retry').onclick=run(()=>recoverRenewal(true));
 modal.onclick=e=>{if(e.target===modal)closeDispatchDetail();};
 d.addEventListener('keydown',e=>{
  if(modal.hidden)return;
  if(e.key==='Escape'){e.preventDefault();closeDispatchDetail();return;}
  if(e.key!=='Tab')return;
  const items=[...modal.querySelectorAll('button,input,select,textarea,a[href],[tabindex="0"]')].filter(n=>!n.disabled&&!n.closest('[hidden],fieldset[disabled]')&&n.type!=='hidden');
  const first=items[0],last=items[items.length-1];
  if(!first)return;
  if(!modal.contains(d.activeElement)||(e.shiftKey&&d.activeElement===first)||(!e.shiftKey&&d.activeElement===last)){
   e.preventDefault();(e.shiftKey?last:first).focus();
  }
 });
 d.addEventListener('focusin',e=>{if(!modal.hidden&&!modal.contains(e.target))$('close-detail').focus();});
}

function cancelResult(result,number){const o=result?.body??result;if(!o||o.order_no!==number||o.status!=='已取消'||o.offline_refund_status!=='unconfirmed')throw new Error('取消回包不完整或订单不匹配，结果未知；请查询原操作');return o;}
async function verifyDispatchCancellation(result,number){
 cancelResult(result,number);
 const current=await dispatchAPI('orders/'+encodeURIComponent(number)+'/');cancelResult(current,number);
 if(dispatchDetailNumber===number){dispatchDetailGeneration++;renderDispatchDetail(current);}
 await loadDispatchOrders(dispatchOrdersPage);
}
function renewalRecoveryControls(){
 const active=pending?.action==='dispatch.renew_order';
 if($('renewal-retry')){$('renewal-retry').hidden=!active;$('renewal-retry').disabled=writing;$('renewal-retry').onclick=run(()=>recoverRenewal(true));}
 if($('recover-operation'))$('recover-operation').disabled=writing||!!pending?.corrupt||customBusy;
}
function renewalIntent(p){
 if(!p||p.corrupt||p.actor_id!==String(actor?.id)||!p.order_no||!validUUID(p.operation_id)||p.payload?.operation_id!==p.operation_id||!Number.isInteger(p.payload.units))throw new Error('原续单身份或请求损坏，请人工核查；不会换号');
 return 'orders/'+encodeURIComponent(p.order_no)+'/renewals/';
}
function renewalResult(r,p){
 if(!r||r.status!=='succeeded'||r.operation_id!==p.operation_id||String(r.actor_id)!==p.actor_id||r.order_no!==p.order_no||r.units!==p.payload.units||r.received_amount_yuan!==p.payload.received_amount_yuan||!r.renewal_order_no)throw new Error('原续单回执不匹配，结果仍未知');
}
async function verifyRenewal(p,result,view){
 const path=renewalIntent(p);if(result)renewalResult(result,p);
 const r=await dispatchAPI(path+encodeURIComponent(p.operation_id)+'/');renewalResult(r,p);
 const parent=await dispatchAPI('orders/'+encodeURIComponent(p.order_no)+'/');
 const child=await dispatchAPI('orders/'+encodeURIComponent(r.renewal_order_no)+'/');
 if(pending!==p||parent.order_no!==p.order_no||child.order_no!==r.renewal_order_no||child.parent_order_no!==p.order_no||child.paid!==true||child.payment_method!=='staff_offline')throw new Error('原单与续单身份读回不一致，请继续查询原操作');
 if(Array.isArray(parent.renewal_adjustment_records)){
  const original=parent.renewal_adjustment_records.find(o=>o.order_no===r.renewal_order_no);
  if(!original||original.original_paid!==true||original.original_status!=='已完成'||!Number.isSafeInteger(r.receipt_id)||original.original_receipt_id!==r.receipt_id||original.original_hours!==r.added_booked_hours||amountCents(original.original_amount_yuan)!==amountCents(r.received_amount_yuan)||amountCents(original.original_received_amount_yuan)!==amountCents(r.received_amount_yuan))throw new Error('续单原始购买或收款凭证不一致，请继续查询原操作');
 }else if(!parent.renewal_summary?.renewals.some(o=>o.order_no===r.renewal_order_no)||child.status!=='已完成'||child.amount_yuan!==r.received_amount_yuan)throw new Error('原单与续单读回不一致，请继续查询原操作');
 if(ownsAdjustmentView(view)&&view.number===p.order_no){dispatchDetailGeneration++;renderDispatchDetail(parent);view={...view,generation:dispatchDetailGeneration};}
 savePending(null);notice('续单已核实：'+p.order_no+' → '+r.renewal_order_no+'，原购买追加 '+r.added_booked_hours+' 小时；原计时不变，当前有效时长与金额以详情为准。',false,view);
 try{await loadDispatchOrders(dispatchOrdersPage);}catch(e){if(!stopped)notice('续单已核实，列表刷新失败，请重新查询。'+e.message,true,view);}
}
async function recoverRenewal(retry){
 if(writing)throw new Error('原续单仍在提交，请稍后查询');const p=pending,path=renewalIntent(p),view=adjustmentView();
 writing=true;pendingControls();dispatchControls();
 try{await identity('dispatch.use_console');let result;if(retry)result=await dispatchAPI(path,p.payload);await verifyRenewal(p,result,view);}
 catch(e){throw new Error('续单结果未知，已保留原账号、原单和操作号：'+e.message);}
 finally{writing=false;pendingControls();dispatchControls();}
}
function renderRenewal(o,box){
 if(o.source!=='staff'||o.order_type==='renewal')return;
 const summary=o.renewal_summary;
 if(summary)box.append(text('p','原单每份 '+summary.unit_booked_hours+' 小时 · 已续 '+summary.renewal_count+' 次 · 累计 '+summary.total_booked_hours+' 小时 · 当前有效金额 '+orderMoney(summary.total_paid_amount_yuan)));
 if(o.can_renew_dispatch!==true){box.append(text('p',o.renewal_block_reason||'当前不能确认续单资格，请刷新详情'));return;}
 const form=d.createElement('form'),fields=d.createElement('fieldset');form.dataset.operationForm='true';
 const units=d.createElement('input');Object.assign(units,{id:'renewal-units',type:'number',min:'1',max:'10',step:'1',value:'1'});
 const label=text('label','追加份数（按原单整份）');label.append(units);
 const quick=text('span','');[1,2,3].forEach(n=>{const b=text('button',n+'份');b.type='button';b.onclick=()=>{units.value=String(n);units.dispatchEvent(new root.Event('input'));};quick.append(b);});
 const quoteButton=text('button','核算续单价格');quoteButton.type='button';quoteButton.id='renewal-quote';
 const amount=text('p','请先核价');amount.id='renewal-amount';
 const received=d.createElement('input');received.type='checkbox';received.id='renewal-received';
 const receivedLabel=text('label','已核实收到本次报价的线下款');receivedLabel.append(received);
 const note=d.createElement('input');note.id='renewal-note';note.maxLength=200;const noteLabel=text('label','收款说明');noteLabel.append(note);
 const submit=text('button','确认收款并续单');submit.id='renewal-submit';submit.type='button';submit.className='primary';
 let q=null,generation=0;
 function controls(){submit.disabled=!q||!received.checked||!note.value.trim()||writing||!!pending||sharedDispatchBlocked();}
 units.oninput=()=>{generation++;q=null;received.checked=false;amount.textContent='份数变化，请重新核价';controls();};
 note.oninput=received.oninput=controls;
 quoteButton.onclick=run(async()=>{
  const n=Number(units.value),gen=++generation;
  if(!/^[1-9][0-9]*$/.test(units.value)||n>10)throw new Error('请输入1–10整数份');
  quoteButton.disabled=true;
  try{const value=await dispatchAPI('orders/'+encodeURIComponent(o.order_no)+'/renewal-quote/',{units:n});
   if(gen!==generation||dispatchDetailNumber!==o.order_no||!d.contains(form))return;
   if(value.order_no!==o.order_no||String(value.actor_id)!==String(actor.id)||value.units!==n)throw new Error('报价身份不匹配');
   q=value;received.checked=false;amount.textContent='本次 ¥'+q.total_amount_yuan+' · 新增 '+q.added_booked_hours+' 小时（每份 '+q.unit_booked_hours+' 小时）';controls();
  }finally{quoteButton.disabled=false;}
 });
 submit.onclick=run(async()=>{
  if(writing||customBlocked()||pending||dispatchSending||dispatchCtl?.current())throw new Error('请先核实原操作');
  if(!q||!received.checked||!note.value.trim()||dispatchDetailNumber!==o.order_no)throw new Error('请重新核价并确认线下收款');
  if(!root.confirm('原单 '+o.order_no+' 续 '+q.units+' 份，实收 ¥'+q.total_amount_yuan+'，追加 '+q.added_booked_hours+' 小时。不会扣钻石或重置计时，确认？'))return;
  writing=true;pendingControls();dispatchControls();
  const view=adjustmentView();
  try{await identity('dispatch.use_console');const operation_id=root.crypto.randomUUID();
   const p={actor_id:String(actor.id),operation_id,order_no:o.order_no,action:'dispatch.renew_order',payload:{operation_id,units:q.units,quote_version:q.quote_version,received:true,received_amount_yuan:q.total_amount_yuan,receipt_note:note.value.trim()}};
   savePending(p);const r=await dispatchAPI(renewalIntent(p),p.payload);await verifyRenewal(p,r,view);
  }catch(e){throw new Error('续单结果未知，已保留原操作号，请查询原操作：'+e.message);}
  finally{writing=false;pendingControls();dispatchControls();controls();}
 });
 fields.append(text('h3','原单续单'),label,quick,quoteButton,amount,receivedLabel,noteLabel,submit);form.append(fields);box.append(form);controls();
}
function orderValue(value,empty='未记录'){
 return value!==null&&value!==undefined&&value!==''&&['string','number'].includes(typeof value)?String(value):empty;
}
function orderTime(value){
 if(!value)return '未记录';const date=new root.Date(value);if(!Number.isFinite(date.getTime()))return '未记录';
 return new root.Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(date).replace(/\//g,'-');
}
function orderSource(source){return source==='staff'?'客服派单':source==='self'?'小程序订单':source==='legacy'?'历史':'未知来源';}
function orderMoney(value){return typeof value==='string'&&/^[0-9]+(?:\.[0-9]{1,2})?$/.test(value)?'¥'+value:'未记录';}
function orderFacts(title,rows){
 const section=text('section','');section.className='order-detail-section';section.append(text('h4',title));
 const list=text('dl','');list.className='order-facts';
 rows.forEach(([label,value,wide])=>{const group=text('div','');if(wide)group.className='wide';group.append(text('dt',label),text('dd',orderValue(value)));list.append(group);});
 section.append(list);return section;
}
function renderCompletion(o,box){
 if(o.status!=='进行中'||o.order_type==='renewal')return;
 let c=o.countdown,started=root.performance.now();
 const section=text('section','');section.className='order-detail-section';
 const display=text('p','');display.id='order-countdown';section.append(text('h4','服务倒计时'),display);
 function tick(){
  if(!display.isConnected){root.clearInterval(timer);root.clearInterval(refresh);return;}
  if(!c){display.textContent='暂无计时信息';return;}
  const left=Math.max(0,c.remaining_seconds-(c.paused?0:Math.floor((root.performance.now()-started)/1000)));
  const h=String(Math.floor(left/3600)).padStart(2,'0'),m=String(Math.floor(left%3600/60)).padStart(2,'0'),s=String(left%60).padStart(2,'0');
  display.textContent=h+':'+m+':'+s+(c.paused?' · 已暂停':c.automatic?' · 到期按正常规则自动完单':' · 历史订单不会自动完单');
 }
 const timer=root.setInterval(tick,1000);
 const refresh=root.setInterval(async()=>{
  if(!display.isConnected||dispatchDetailNumber!==o.order_no)return;
  try{
   const current=await api('dispatch/orders/'+encodeURIComponent(o.order_no)+'/',null,true,'dispatch.use_console');
   if(!display.isConnected||dispatchDetailNumber!==o.order_no)return;
   if(current.status!=='进行中'){await loadDispatchDetail(o.order_no);return;}
   c=current.countdown;started=root.performance.now();tick();
  }catch(_){} // Keep the last display; the server remains authoritative.
 },15000);
 const button=text('button','结束整单');button.id='order-complete-submit';button.type='button';
 button.onclick=run(async()=>{
  if(writing||pending||dispatchSending||dispatchCtl?.current())throw new Error('原操作正在处理，请稍后重试');
  if(dispatchDetailNumber!==o.order_no)throw new Error('详情已变化，请重新打开');
  writing=true;button.disabled=true;
  try{
   const result=await api('dispatch/orders/'+encodeURIComponent(o.order_no)+'/complete/',{},true,'dispatch.use_console');
   if(result.order_no!==o.order_no||result.status!=='已完成')throw new Error('结束结果尚未确认，请刷新订单详情');
   if(dispatchDetailNumber===o.order_no)await loadDispatchDetail(o.order_no);
   notice('订单已正常完成：'+o.order_no);
  }catch(e){throw new Error('结束结果未确认，请刷新订单详情核实：'+e.message);}
  finally{writing=false;button.disabled=false;pendingControls();dispatchControls();}
 });
 section.append(button);box.append(section);tick();
}
function customTargetNames(o){return Array.isArray(o.target_players)?o.target_players.map(p=>p.name+' · '+p.status).join('、'):'';}
function renderOrderFields(o,box){
 if(o.identity_conflict){const warning=text('p','归属冲突，请按订单号人工核对；同名不代表同一人。');warning.className='warning';box.append(warning);}
 box.append(orderFacts('订单与老板',[
  ['订单号',o.order_no],['老板',o.boss_nickname||o.nickname],['线下称呼',o.nickname],
  ['小程序展示ID',o.boss_display_id||'未关联'],['老板档案编号',o.boss_profile_id||'未关联'],['线下客户编号',o.customer_number||'未关联'],
  ['订单来源',orderSource(o.source)],['发单人',o.created_by],['创建时间（北京时间）',orderTime(o.created_at)]
 ]));
 box.append(orderFacts('服务信息',[
  ['商品',o.content_mode==='custom'?o.service_name:o.package_name],['规格',o.content_mode==='custom'?'本单自定义':o.spec_name||'默认规格'],[o.content_mode==='custom'?'购买服务量':'预约时长',o.content_mode==='custom'?(o.billing_unit==='order'?'保底按单':orderValue(o.purchased_hours)+' 小时（原购）'):o.hours==null?'未记录':orderValue(o.hours)+' 小时'],
  ['服务人数',o.required_players==null?'未记录':orderValue(o.required_players)+' 人'],['陪玩阵容',Array.isArray(o.players)&&o.players.length?o.players.join('、'):'等待接单',true],
  ['游戏 / 房间',o.game_id||'未填写',true],[o.content_mode==='custom'?'服务内容 / 完成要求':'订单备注',o.content_mode==='custom'?o.service_content:o.boss_note||'无',true]
 ]));
 if(o.content_mode==='custom')box.append(orderFacts('本单购买依据',[
  [o.billing_unit==='order'?'本单原价':'原购整组小时价',orderMoney(o.unit_price_yuan)],['原购金额',orderMoney(o.purchased_amount_yuan)],
  ...(o.billing_unit==='hour'?[['当前有效小时',o.total_booked_hours??o.hours]]:[]),
  ['接单方式',o.fulfillment_mode==='targeted'?'指定邀请':'大厅公开'],['指定原名单',customTargetNames(o)||'无（公开接单）',true]
 ]));
 const payment=[['订单金额',orderMoney(o.amount_yuan)],['收款状态',o.paid===true?'已记收款':o.paid===false?'未记收款':'未记录'],['付款方式',o.payment_method==='staff_offline'?'线下收款':o.payment_method?'其他方式':'未记录'],['收款记录',o.receipt_note||'未填写',true]];
 if(o.parent_order_no)payment.push(['关联原单',o.parent_order_no,true]);
 if(o.effective_service_amount_yuan!==undefined)payment.push(['含续单当前有效金额',orderMoney(o.effective_service_amount_yuan)]);
 if(o.recorded_received_amount_yuan!==undefined)payment.push(['含续单记录实收',orderMoney(o.recorded_received_amount_yuan)]);
 if(o.cancel_reason)payment.push(['取消原因',o.cancel_reason,true]);
 if(o.canceled_at)payment.push(['取消时间（北京时间）',orderTime(o.canceled_at)]);
 if(o.offline_refund_status==='unconfirmed')payment.push(['线下退款','线下退款待人工核实',true]);
 box.append(orderFacts('收款与处理记录',payment));
}
/* Renewal duration uses final integer hours, never the positive-money validator. */
const adjustmentPermission='staff_console.adjust_renewals';
const integerHours=value=>typeof value==='string'&&/^(0|[1-9][0-9]*)$/.test(value);
const adjustmentAPI=(path,body)=>api('dispatch/'+path,body,true,adjustmentPermission);
function adjustmentControls(){
 const permitted=actor?.permissions.includes(adjustmentPermission);
 d.querySelectorAll('[data-renewal-adjust]').forEach(n=>n.disabled=!permitted||n.dataset.canAdjust!=='true'||writing||!!pending||sharedDispatchBlocked());
 const fields=$('renewal-adjust-form')?.querySelector('fieldset');if(fields){fields.dataset.protected=String(!permitted);fields.disabled=!permitted||writing||!!pending||sharedDispatchBlocked();}
}
function adjustmentView(){return {number:dispatchDetailNumber,generation:dispatchDetailGeneration};}
function ownsAdjustmentView(view){return !stopped&&view?.number===dispatchDetailNumber&&view?.generation===dispatchDetailGeneration&&!$('detail-dialog').hidden;}
function amountCents(value,signed=false){
 if(typeof value!=='string'||!(signed?/^-?(0|[1-9][0-9]*)(\.[0-9]{1,2})?$/:/^(0|[1-9][0-9]*)(\.[0-9]{1,2})?$/).test(value))throw new Error('预览或回执金额格式异常，请重新核对');
 const negative=value.startsWith('-'),parts=(negative?value.slice(1):value).split('.');return (negative?-1n:1n)*(BigInt(parts[0])*100n+BigInt((parts[1]||'').padEnd(2,'0')));
}
function wageSignature(rows){
 if(!Array.isArray(rows))throw new Error('工资预览缺失');const seen=new Set();
 const entries=rows.map(r=>{
  if(!r||!Number.isSafeInteger(r.player_id)||r.player_id<=0||seen.has(r.player_id)||typeof r.player_name!=='string'||typeof r.applied_to_pending!=='boolean'||(r.earning_id!==null&&(!Number.isSafeInteger(r.earning_id)||r.earning_id<=0))||(r.applied_to_pending&&r.earning_id===null))throw new Error('工资身份或状态不完整');seen.add(r.player_id);
  const before=amountCents(r.before_net_fish),after=amountCents(r.after_net_fish),delta=amountCents(r.delta_net_fish,true);if(after-before!==delta)throw new Error('工资变化金额不一致');
  return [r.player_id,r.player_name,r.earning_id,r.applied_to_pending,String(before),String(after),String(delta)];
 });return JSON.stringify(entries.sort((a,b)=>a[0]-b[0]));
}
function validateAdjustmentQuote(q){
 if(!q||q.can_submit!==true||!['target_hours','current_hours','original_hours','hours_max'].every(k=>integerHours(q[k]))||q.hours_min!=='0'||q.hours_step!=='1'||q.hours_max!==q.original_hours||q.original_hours==='0'||BigInt(q.target_hours)>BigInt(q.original_hours)||BigInt(q.current_hours)>BigInt(q.original_hours)||!Number.isSafeInteger(q.adjustment_version)||q.adjustment_version<0||typeof q.quote_version!=='string'||!q.quote_version.trim())throw new Error('预览小时、版本或报价不完整，请重新查询');
 const original=amountCents(q.original_received_amount_yuan),before=amountCents(q.current_amount_yuan),after=amountCents(q.target_amount_yuan),refundBefore=amountCents(q.pending_refund_before_yuan),refundAfter=amountCents(q.pending_refund_after_yuan);
 if(original-before!==refundBefore||original-after!==refundAfter||after-before!==amountCents(q.amount_delta_yuan,true)||refundAfter-refundBefore!==amountCents(q.pending_refund_delta_yuan,true)||after*BigInt(q.original_hours)!==original*BigInt(q.target_hours)||before*BigInt(q.original_hours)!==original*BigInt(q.current_hours))throw new Error('预览金额、小时或待退差额不一致，请重新核对');wageSignature(q.wage_changes);
}
function adjustmentIntent(p){
 if(!p||p.corrupt||p.action!=='dispatch.adjust_renewal'||p.actor_id!==String(actor?.id)||!validUUID(p.operation_id)||p.operation_id!==p.operation_id.toLowerCase()||!p.root_order_no||!p.renewal_order_no||p.root_order_no===p.renewal_order_no||p.payload?.operation_id!==p.operation_id||!integerHours(p.payload.target_hours)||!p.preview||p.preview.target_hours!==p.payload.target_hours||p.preview.root_order_no!==p.root_order_no||p.preview.renewal_order_no!==p.renewal_order_no||String(p.preview.actor_id)!==p.actor_id||p.preview.quote_version!==p.payload.quote_version||p.payload.service_unperformed_confirmed!==true||p.payload.refund_unpaid_confirmed!==true||typeof p.payload.reason!=='string'||!p.payload.reason.trim()||[...p.payload.reason].length>2000)throw new Error('原调整身份或完整请求损坏，请人工核对；不会换号或重发');
 validateAdjustmentQuote(p.preview);return 'renewals/'+encodeURIComponent(p.renewal_order_no)+'/duration-adjustments/';
}
function adjustmentResult(r,p){
 const q=p.preview;
 if(!r||r.status!=='succeeded'||String(r.actor_id)!==p.actor_id||r.operation_id!==p.operation_id||r.root_order_no!==p.root_order_no||r.renewal_order_no!==p.renewal_order_no||r.after_hours!==p.payload.target_hours||r.before_hours!==q.current_hours||r.before_amount_yuan!==q.current_amount_yuan||r.after_amount_yuan!==q.target_amount_yuan||r.original_received_amount_yuan!==q.original_received_amount_yuan||r.pending_refund_yuan!==q.pending_refund_after_yuan||!['pending','none'].includes(r.refund_status)||typeof r.no_change!=='boolean'||!Number.isSafeInteger(r.adjustment_version)||!Array.isArray(r.wage_changes)||typeof r.completed_at!=='string'||!Number.isFinite(new root.Date(r.completed_at).getTime()))throw new Error('调整回执身份、目标小时或金额不匹配，结果仍未知');
 if(r.refund_status!==(amountCents(r.pending_refund_yuan)>0n?'pending':'none')||r.no_change!==(q.target_hours===q.current_hours)||r.adjustment_version!==q.adjustment_version+(r.no_change?0:1)||(r.no_change?r.adjustment_id!==null:!Number.isSafeInteger(r.adjustment_id)||r.adjustment_id<=0)||wageSignature(r.wage_changes)!==wageSignature(q.wage_changes))throw new Error('调整回执版本、待退状态或逐人工资不一致，结果仍未知');
}
function showAdjustmentReceipt(r){
 const box=$('renewal-adjustment-receipt');box.hidden=false;
 box.replaceChildren(text('h2','续单调整已核实'),text('p','原单 '+r.root_order_no+' → 本次续单 '+r.renewal_order_no+' · 操作号 '+r.operation_id),text('p',r.before_hours+' → '+r.after_hours+' 小时 · 有效金额 '+orderMoney(r.before_amount_yuan)+' → '+orderMoney(r.after_amount_yuan)),text('p','原始实收 '+orderMoney(r.original_received_amount_yuan)+' · 待线下退款 '+orderMoney(r.pending_refund_yuan)+' · 未登记已退；没有实际退款'+(r.no_change?'。目标未变化，未重复记账。':'。')));
}
async function refreshAdjustmentView(number,view){
 if(!ownsAdjustmentView(view)||view.number!==number)return;
 const gen=++dispatchDetailGeneration;
 try{
  const detail=await dispatchAPI('orders/'+encodeURIComponent(number)+'/');
  if(stopped||gen!==dispatchDetailGeneration||dispatchDetailNumber!==number)return;
  if(detail?.order_no!==number)throw new Error('详情订单号不匹配');renderDispatchDetail(detail);
 }catch(e){if(!stopped&&gen===dispatchDetailGeneration&&dispatchDetailNumber===number)notice('调整已核实，当前详情刷新失败，请重新查询；已核实回执保留。'+e.message,true,{number,generation:gen});}
}
async function verifyAdjustment(p,result,view){
 const path=adjustmentIntent(p);if(result)adjustmentResult(result,p);
 const receipt=await adjustmentAPI(path+encodeURIComponent(p.operation_id)+'/');
 if(pending!==p)throw new Error('原操作查询已过期');adjustmentResult(receipt,p);
 // Immutable receipt verification is independent of the currently open detail.
 root.sessionStorage.setItem('staff-adjustment-receipt-'+p.actor_id,JSON.stringify(receipt));
 showAdjustmentReceipt(receipt);savePending(null);
 notice('调整已核实：原单 '+p.root_order_no+' → 续单 '+p.renewal_order_no+'，最终保留 '+receipt.after_hours+' 小时；待线下退款 '+orderMoney(receipt.pending_refund_yuan)+'，未登记已退。',false,view);
 await refreshAdjustmentView(p.root_order_no,view);
}
async function recoverAdjustment(){
 if(writing)throw new Error('原操作仍在处理，请稍后查询');const p=pending,view=adjustmentView();adjustmentIntent(p);
 writing=true;pendingControls();dispatchControls();
 try{await identity(adjustmentPermission);await verifyAdjustment(p,null,view);}
 catch(e){notice('调整结果未知，已保留原账号、原续单和操作号；不重发、不换号。'+e.message,true,view);}
 finally{writing=false;pendingControls();dispatchControls();}
}
function renderWageChanges(rows,box){
 const list=text('ul','');list.className='order-timeline';
 rows.forEach(row=>{const item=text('li','');item.append(text('strong',row.player_name+' · #'+row.player_id),text('p',row.before_net_fish+' → '+row.after_net_fish+' 鱼干（变化 '+row.delta_net_fish+'）'),text('p',row.applied_to_pending?'待审核工资：调整现有待审核金额':'未结算，按调整后金额计薪'));list.append(item);});
 box.append(list);if(!rows.length)box.append(text('p','暂无可展示的工资变化，以服务端资格校验为准。'));
}
function renderAdjustmentForm(o,row,item,entry){
 d.querySelectorAll('#renewal-adjust-form').forEach(n=>n.remove());
 d.querySelectorAll('[data-renewal-adjust]').forEach(n=>n.setAttribute('aria-expanded','false'));entry.setAttribute('aria-expanded','true');
 const view=dispatchDetailGeneration,form=text('form',''),fields=text('fieldset','');form.id='renewal-adjust-form';form.dataset.operationForm='true';
 const hours=d.createElement('input');Object.assign(hours,{id:'renewal-adjust-hours',type:'number',min:'0',step:'1',max:row.original_hours,value:row.effective_hours,required:true});hours.inputMode='numeric';
 const label=text('label','最终保留小时（不是减少量，也不是原单总时长）');label.append(hours);
 const help=text('p','允许 0 至原购买 '+orderValue(row.original_hours)+' 小时的整小时调整。0 表示撤销本次续单；超过原购买量请新增续单。已实际退款或退款情况不明，请停止调整并人工核账。');help.className='hint';help.id='renewal-adjust-hint';hours.setAttribute('aria-describedby',help.id);
 const preview=text('button','预览费用与工资');preview.type='button';preview.id='renewal-adjust-preview';preview.className='secondary full';
 const quoteBox=text('div','请先预览');quoteBox.id='renewal-adjust-quote';quoteBox.setAttribute('role','status');quoteBox.setAttribute('aria-live','polite');
 const reason=d.createElement('textarea');reason.id='renewal-adjust-reason';reason.required=true;reason.maxLength=2000;const reasonLabel=text('label','调整原因（必填，最多2000字）');reasonLabel.append(reason);
 const refund=d.createElement('input');refund.type='checkbox';refund.id='renewal-adjust-refund';
 const refundLabel=text('label','');refundLabel.className='check';refundLabel.append(refund,text('span','我已逐笔核实本次续单尚未实际退款；不是仅根据未登记已退提示判断'));
 const submit=text('button','确认调整续单时长');submit.type='button';submit.id='renewal-adjust-submit';submit.className='primary full';
 let q=null,generation=0;
 const current=()=>!stopped&&view===dispatchDetailGeneration&&dispatchDetailNumber===o.order_no&&d.contains(form);
 function controls(){submit.disabled=!q?.can_submit||!refund.checked||!reason.value.trim()||writing||!!pending||sharedDispatchBlocked()||!actor?.permissions.includes(adjustmentPermission);}
 hours.oninput=()=>{generation++;q=null;refund.checked=false;quoteBox.textContent='小时数变化，请重新预览';controls();};reason.oninput=refund.oninput=controls;
 preview.onclick=run(async()=>{
  const target=hours.value,gen=++generation;q=null;refund.checked=false;controls();
  if(!integerHours(target)||!integerHours(row.original_hours)||BigInt(target)>BigInt(row.original_hours))throw new Error('请输入0至原购买小时数的整数；超出请新增续单');
  allow(adjustmentPermission);preview.disabled=true;
  try{
   const result=await adjustmentAPI('renewals/'+encodeURIComponent(row.order_no)+'/duration-preview/',{target_hours:target});
   if(!current()||gen!==generation)return;
   if(result?.root_order_no!==o.order_no||result.renewal_order_no!==row.order_no||!Number.isSafeInteger(result.actor_id)||String(result.actor_id)!==String(actor.id)||result.target_hours!==target||typeof result.can_submit!=='boolean'||!Array.isArray(result.wage_changes))throw new Error('预览身份不匹配，请重新查询');
   if(result.can_submit===false){quoteBox.replaceChildren(text('p',result.block_reason||'当前不可调整，请人工核对'),text('p','未提交调整；来源不完整时不会推定为零金额。'));return;}
   validateAdjustmentQuote(result);
   if(result.current_hours!==row.effective_hours||result.original_hours!==row.original_hours||result.adjustment_version!==row.adjustment_version||amountCents(result.original_received_amount_yuan)!==amountCents(row.original_received_amount_yuan)||amountCents(result.current_amount_yuan)!==amountCents(row.effective_amount_yuan)||amountCents(result.pending_refund_before_yuan)!==amountCents(row.pending_refund_yuan))throw new Error('预览来源与当前详情不一致，请重新查询原单');
   hours.min=result.hours_min;hours.step=result.hours_step;hours.max=result.hours_max;
   quoteBox.replaceChildren(text('p','原始实收 '+orderMoney(result.original_received_amount_yuan)+' · 当前有效金额 '+orderMoney(result.current_amount_yuan)+' → 调整后 '+orderMoney(result.target_amount_yuan)+'（变化 ¥'+result.amount_delta_yuan+'）'),text('p','待线下退款 '+orderMoney(result.pending_refund_before_yuan)+' → '+orderMoney(result.pending_refund_after_yuan)+'（变化 ¥'+result.pending_refund_delta_yuan+'）；未登记已退，本操作不实际退款。'));
   renderWageChanges(result.wage_changes,quoteBox);q=result;
  }catch(e){if(current()&&gen===generation){quoteBox.textContent='预览未确认：'+e.message;notice('预览未确认：'+e.message,true,{number:o.order_no,generation:view});}}
  finally{preview.disabled=false;controls();}
 });
 submit.onclick=run(async()=>{
  if(writing||customBlocked()||pending||dispatchSending||dispatchCtl?.current())throw new Error('请先核实原操作');
  if(!current()||!q?.can_submit||q.target_hours!==hours.value||!refund.checked||!reason.value.trim()||[...reason.value.trim()].length>2000)throw new Error('请重新预览、填写原因，并完成未实际退款确认');
  const snapshot=JSON.parse(JSON.stringify(q)),why=reason.value.trim(),context={number:o.order_no,generation:view};
  if(!root.confirm('原单 '+o.order_no+' → 本次续单 '+row.order_no+'，最终保留 '+snapshot.target_hours+' 小时，有效金额 '+orderMoney(snapshot.target_amount_yuan)+'，待线下退款 '+orderMoney(snapshot.pending_refund_after_yuan)+'。不收补款，不执行实际退款。确认？'))return;
  writing=true;pendingControls();dispatchControls();
  try{
   await identity(adjustmentPermission);if(!current()||!q||q.quote_version!==snapshot.quote_version||hours.value!==snapshot.target_hours)throw new Error('页面或预览已变化，未提交，请重新预览');
   const operation_id=root.crypto.randomUUID(),p={actor_id:String(actor.id),operation_id,root_order_no:o.order_no,renewal_order_no:row.order_no,action:'dispatch.adjust_renewal',preview:snapshot,payload:{operation_id,target_hours:snapshot.target_hours,quote_version:snapshot.quote_version,reason:why,service_unperformed_confirmed:true,refund_unpaid_confirmed:true}};
   const path=adjustmentIntent(p);savePending(p);const result=await adjustmentAPI(path,p.payload);await verifyAdjustment(p,result,context);
  }catch(e){notice((pending?'调整结果未知，已保留原账号、原续单、完整请求和操作号；请查询原操作，不要重发。':'尚未提交调整：')+e.message,true,context);}
  finally{writing=false;pendingControls();dispatchControls();controls();}
 });
 form.onsubmit=e=>{e.preventDefault();submit.click();};
 fields.append(text('h4','调整续单 '+row.order_no),label,help,preview,quoteBox,reasonLabel,refundLabel,submit);form.append(fields);item.append(form);controls();pendingControls();hours.focus();
}
function renderAdjustmentRecords(o,box){
 const records=o.renewal_adjustment_records;if(!Array.isArray(records))return false;
 const section=text('section','');section.className='order-detail-section';section.append(text('h4','关联续单（含已撤销记录）'));const list=text('ol','');list.className='order-timeline renewal-adjustments';
 records.forEach(row=>{
  if(!row||typeof row.order_no!=='string')return;
  const item=text('li','');item.dataset.renewalRecord=row.order_no;
  item.append(text('strong',row.order_no+' · '+orderValue(row.status)),text('p','原购买 '+orderValue(row.original_hours)+' 小时 / '+orderMoney(row.original_amount_yuan)+' · 原始实收 '+orderMoney(row.original_received_amount_yuan)),text('p','当前保留 '+orderValue(row.effective_hours)+' 小时 · 当前有效金额 '+orderMoney(row.effective_amount_yuan)),text('p','待线下退款 '+orderMoney(row.pending_refund_yuan)+' · 未登记已退'));
  if(Array.isArray(row.adjustments))row.adjustments.forEach(a=>item.append(text('p',orderTime(a.created_at)+' · '+orderValue(a.actor_name)+' · '+orderValue(a.before_hours)+' → '+orderValue(a.after_hours)+' 小时 · '+orderValue(a.reason))));
  const permitted=actor?.permissions.includes(adjustmentPermission),entry=text('button','调整续单时长');entry.type='button';entry.className='secondary full';entry.dataset.renewalAdjust=row.order_no;entry.dataset.canAdjust=String(row.can_adjust===true);entry.disabled=!permitted||row.can_adjust!==true;entry.setAttribute('aria-expanded','false');
  if(!permitted||row.can_adjust!==true)item.append(text('p',!permitted?'没有调整续单权限':row.block_reason||'当前不可调整，请人工核对'));
  entry.onclick=run(()=>{allow(adjustmentPermission);if(dispatchDetailNumber!==o.order_no||row.can_adjust!==true)throw new Error('续单资格已变化，请重新查询');renderAdjustmentForm(o,row,item,entry);});item.append(entry);list.append(item);
 });section.append(list);if(!records.length)section.append(text('p','暂无关联续单'));box.append(section);return true;
}
/* Cumulative final renewal hours: immutable intent and dedicated receipt. */
const totalAction='dispatch.adjust_renewal_total';
let totalFormControls=()=>{};
const totalHours=v=>typeof v==='string'&&/^(0|[1-9][0-9]{0,8})$/.test(v);
function totalMoney(v,signed=false){if(typeof v!=='string'||!(signed?/^-?(0|[1-9][0-9]*)\.[0-9]{2}$/:/^(0|[1-9][0-9]*)\.[0-9]{2}$/).test(v))throw new Error('累计金额格式异常');return amountCents(v,signed);}
function totalWages(rows){
 wageSignature(rows);rows.forEach(r=>totalMoney(r.delta_net_fish,true));
 return JSON.stringify(rows.map(r=>{
  const b=totalMoney(r.before_gross_fish),a=totalMoney(r.after_gross_fish),bc=totalMoney(r.before_commission_fish),ac=totalMoney(r.after_commission_fish),rate=totalMoney(r.commission_rate);
  if(b-bc!==totalMoney(r.before_net_fish)||a-ac!==totalMoney(r.after_net_fish)||rate>10000n)throw new Error('工资总额、抽成或净额不守恒');
  return [r.player_id,r.player_name,r.earning_id,r.applied_to_pending,r.before_net_fish,r.after_net_fish,r.delta_net_fish,r.before_gross_fish,r.after_gross_fish,r.commission_rate,r.before_commission_fish,r.after_commission_fish];
 }).sort((a,b)=>a[0]-b[0]));
}
function validateTotalQuote(q,number,target,actorId){
 if(!q||q.can_submit!==true||q.root_order_no!==number||!Number.isSafeInteger(q.actor_id)||String(q.actor_id)!==String(actorId)||q.target_hours!==target||!['root_hours','current_hours','target_hours'].every(k=>totalHours(q[k]))||q.root_hours==='0'||q.hours_min!=='0'||q.hours_step!=='1'||typeof q.quote_version!=='string'||!q.quote_version.trim()||!Array.isArray(q.allocations))throw new Error('累计预览身份、小时、版本或资格不完整');
 const received=totalMoney(q.recorded_received_amount_yuan),before=totalMoney(q.current_renewal_amount_yuan),after=totalMoney(q.target_renewal_amount_yuan),add=totalMoney(q.additional_payment_yuan),rb=totalMoney(q.pending_refund_before_yuan),ra=totalMoney(q.pending_refund_after_yuan);
 if(received-before!==rb||received+add-after!==ra||after-before!==totalMoney(q.amount_delta_yuan,true)||ra-rb!==totalMoney(q.pending_refund_delta_yuan,true))throw new Error('累计预览金额或待退差额不守恒');
 let bh=0n,ah=0n,ba=0n,aa=0n,original=0n,added=0n;const seen=new Set();let newCount=0;
 for(const a of q.allocations){
  if(!a||!['original_hours','current_hours','target_hours'].every(k=>totalHours(a[k]))||a.original_hours==='0'||!Number.isSafeInteger(a.version)||a.version<0||!['unchanged','shrink','restore','new'].includes(a.kind))throw new Error('逐笔分配来源不完整');
  const oh=BigInt(a.original_hours),b=BigInt(a.current_hours),t=BigInt(a.target_hours),o=totalMoney(a.original_amount_yuan),v=totalMoney(a.current_amount_yuan),z=totalMoney(a.target_amount_yuan);
  if(b>oh||t>oh||v*oh!==o*b||z*oh!==o*t)throw new Error('逐笔小时与金额不守恒');
  if(a.kind==='new'){if(++newCount>1||a.renewal_order_no!==null||a.renewal_index!==null||a.version!==0||b!==0n||t!==oh)throw new Error('新增购买来源异常');added+=z;}
  else {if(typeof a.renewal_order_no!=='string'||!a.renewal_order_no||seen.has(a.renewal_order_no)||!Number.isSafeInteger(a.renewal_index)||a.renewal_index<1||a.kind!==(t<b?'shrink':t>b?'restore':'unchanged'))throw new Error('逐笔订单或分配方向异常');seen.add(a.renewal_order_no);original+=o;}
  bh+=b;ah+=t;ba+=v;aa+=z;
 }
 if(bh!==BigInt(q.current_hours)||ah!==BigInt(target)||ba!==before||aa!==after||original!==received||added!==add)throw new Error('累计与逐笔分配不一致');
 totalWages(q.wage_changes);
}
function guardTotalStorage(p){
 const raw=root.sessionStorage.getItem(storageKey());if(pending!==p||raw!==(p?JSON.stringify(p):null)){if(raw!==null)restorePending();pendingControls();dispatchControls();throw new Error('持久化原操作已变化，保留现有记录，停止旧请求；请刷新核实');}
}
function totalIntent(p){
 const b=p?.payload,q=p?.preview;
 if(!p||p.corrupt||p.action!==totalAction||p.actor_id!==String(actor?.id)||typeof p.root_order_no!=='string'||!p.root_order_no||!validUUID(p.operation_id)||p.operation_id!==p.operation_id.toLowerCase()||b?.operation_id!==p.operation_id||b.quote_version!==q?.quote_version||b.service_unperformed_confirmed!==true||b.refund_unpaid_confirmed!==true||typeof b.reason!=='string'||!b.reason.trim()||[...b.reason].length>2000)throw new Error('原累计操作身份或完整请求损坏；不换号不重发');
 validateTotalQuote(q,p.root_order_no,b.target_hours,p.actor_id);
 const positive=totalMoney(q.additional_payment_yuan)>0n;
 if(b.received!==positive||b.received_amount_yuan!==q.additional_payment_yuan||typeof b.receipt_note!=='string'||(positive?(!b.receipt_note.trim()||[...b.receipt_note].length>200):b.receipt_note!==''))throw new Error('原累计操作收款说明或金额不匹配');
 return 'orders/'+encodeURIComponent(p.root_order_no)+'/renewal-total-adjustments/';
}
function totalResult(r,p){
 const q=p.preview;
 if(!r||r.status!=='succeeded'||r.actor_id!==q.actor_id||r.operation_id!==p.operation_id||r.root_order_no!==p.root_order_no||r.before_hours!==q.current_hours||r.after_hours!==p.payload.target_hours||r.before_renewal_amount_yuan!==q.current_renewal_amount_yuan||r.after_renewal_amount_yuan!==q.target_renewal_amount_yuan||r.received_additional_yuan!==q.additional_payment_yuan||r.pending_refund_yuan!==q.pending_refund_after_yuan||r.no_change!==(q.current_hours===q.target_hours)||totalMoney(r.recorded_received_amount_yuan)!==totalMoney(q.recorded_received_amount_yuan)+totalMoney(q.additional_payment_yuan)||totalWages(r.wage_changes)!==totalWages(q.wage_changes)||typeof r.completed_at!=='string'||!Number.isFinite(new root.Date(r.completed_at).getTime())||!Array.isArray(r.changes))throw new Error('累计回执身份、金额、小时或工资不匹配，仍保留原请求');
 const changed=q.allocations.filter(a=>a.kind!=='unchanged'),ids=new Set(),numbers=new Set();
 if(changed.length!==r.changes.length)throw new Error('累计回执逐笔凭证缺失');
 changed.forEach((a,i)=>{const c=r.changes[i];if(!c||c.kind!==a.kind||!validUUID(c.operation_id)||c.operation_id===p.operation_id||ids.has(c.operation_id)||typeof c.renewal_order_no!=='string'||!c.renewal_order_no||numbers.has(c.renewal_order_no)||c.before_hours!==a.current_hours||c.after_hours!==a.target_hours||c.after_amount_yuan!==a.target_amount_yuan)throw new Error('累计回执逐笔来源不匹配');ids.add(c.operation_id);numbers.add(c.renewal_order_no);
  if(a.kind==='new'){if(!Number.isSafeInteger(c.receipt_id)||c.receipt_id<=0||c.original_hours!==a.original_hours)throw new Error('新增购买凭证缺失');}
  else if(c.renewal_order_no!==a.renewal_order_no||!Number.isSafeInteger(c.adjustment_id)||c.adjustment_id<=0||c.adjustment_version!==a.version+1)throw new Error('调整凭证版本不匹配');
 });
}
function showTotalReceipt(r,view){
 const render=box=>{if(!box)return;box.hidden=false;box.replaceChildren(text('h3','累计续单调整已核实'),text('p','原单 '+r.root_order_no+' · 操作号 '+r.operation_id),text('p','续单 '+r.before_hours+' → '+r.after_hours+' 小时（不含原单） · 有效金额 '+orderMoney(r.before_renewal_amount_yuan)+' → '+orderMoney(r.after_renewal_amount_yuan)),text('p','续单原始实收 '+orderMoney(r.recorded_received_amount_yuan)+' · 本次另补款 '+orderMoney(r.received_additional_yuan)+' · 待线下退款 '+orderMoney(r.pending_refund_yuan)+'。不自动转账，不代表实际已退款。'+(r.no_change?'目标未变化，未重复记账。':'')));renderWageChanges(r.wage_changes,box);};
 render($('renewal-total-receipt'));if(view?.number===r.root_order_no&&ownsAdjustmentView(view))render($('detail-total-receipt'));
}
function restoreTotalReceipt(){
 try{const saved=JSON.parse(root.sessionStorage.getItem('staff-renewal-total-receipt-'+actor.id));if(!saved)return;totalIntent(saved.intent);totalResult(saved.receipt,saved.intent);showTotalReceipt(saved.receipt,null);$('renewal-total-receipt').prepend(text('p','本机保留的已核实不可变回执；当前订单状态以重新查询为准。'));}catch(_){/* An invalid cached display never resolves pending intent. */}
}
async function verifyTotal(p,result,view){
 if(view?.number!==p.root_order_no)view={number:p.root_order_no,generation:-1};
 const path=totalIntent(p);if(result)totalResult(result,p);
 const receipt=await adjustmentAPI(path+encodeURIComponent(p.operation_id)+'/');
 guardTotalStorage(p);totalResult(receipt,p);
 root.sessionStorage.setItem('staff-renewal-total-receipt-'+p.actor_id,JSON.stringify({intent:p,receipt}));showTotalReceipt(receipt,view);savePending(null);
 notice('累计续单已核实：原单 '+p.root_order_no+'，最终续单 '+receipt.after_hours+' 小时；待线下退款 '+orderMoney(receipt.pending_refund_yuan)+'。',false,view);
 await refreshAdjustmentView(p.root_order_no,view);
}
function totalRecoveryControls(){
 for(const id of ['renewal-total-retry','detail-renewal-total-retry']){const button=$(id);if(!button)continue;button.hidden=pending?.action!==totalAction;button.disabled=writing||stopped||!!pending?.corrupt;button.onclick=run(()=>recoverTotal(true));}
}
async function recoverTotal(retry=false){
 if(writing)throw new Error('原累计操作仍在处理，请稍后查询');const p=pending,view=adjustmentView();totalIntent(p);writing=true;pendingControls();dispatchControls();
 try{await identity(adjustmentPermission);allow('dispatch.use_console');guardTotalStorage(p);let result;
  if(retry){if(!root.confirm('仅重试原请求：原单 '+p.root_order_no+'，最终续单 '+p.payload.target_hours+' 小时；操作号 '+p.operation_id+'。使用原账号、原UUID和完整原报价，不换号。确认？'))return;result=await adjustmentAPI(totalIntent(p),p.payload);}
  await verifyTotal(p,result,view);}
 catch(e){notice('累计操作结果未知，原账号、原单、UUID与完整请求均保留；不自动重发或换号。'+e.message,true,view);}
 finally{writing=false;pendingControls();dispatchControls();totalFormControls();}
}
function renderTotal(o,box){
 const section=text('section','');section.className='order-detail-section renewal-total';section.append(text('h3','累计续单时长（小时）'),text('p','填写这张原单下全部续单的最终合计值，不含原单。0 撤销全部有效续单，保留原单及历史；恢复优先使用未退款的已购量。原单仍按原流程正常完成，不重置计时。'));box.append(section);
 const initial=o.renewal_total;
 if(o.can_adjust_renewal_total!==true||!initial?.can_submit){section.append(text('p',o.renewal_total_block_reason||initial?.block_reason||'累计来源或资格不完整，暂不可提交，请重新查询并人工核对。'));return;}
 try{validateTotalQuote(initial,o.order_no,initial.current_hours,actor?.id);}catch(e){section.append(text('p','累计来源未确认：'+e.message));return;}
 const view=adjustmentView(),form=text('form',''),fields=text('fieldset','');form.id='renewal-total-form';form.dataset.operationForm='true';
 const hours=d.createElement('input');Object.assign(hours,{id:'renewal-total-hours',type:'number',min:'0',max:'999999999',step:'1',value:initial.current_hours,required:true});hours.inputMode='numeric';const label=text('label','累计续单时长（小时）');label.append(hours);
 const preview=text('button','预览费用与工资');preview.id='renewal-total-preview';preview.type='button';preview.className='secondary full';const quoteBox=text('div','请先预览');quoteBox.id='renewal-total-quote';quoteBox.setAttribute('role','status');quoteBox.setAttribute('aria-live','polite');
 const reason=d.createElement('textarea');reason.id='renewal-total-reason';reason.maxLength=2000;reason.required=true;const why=text('label','调整原因（必填，最多2000字）');why.append(reason);
 function check(id,label){const input=d.createElement('input');input.type='checkbox';input.id=id;const el=text('label','');el.className='check';el.append(input,text('span',label));return [input,el];}
 const [refund,rl]=check('renewal-total-refund','我已逐笔核实所有受影响续单尚未实际退款；不是仅凭未登记已退判断'),[received,cl]=check('renewal-total-received','我已核实收到本次需另补款的线下款项');
 const receiptBox=text('div','');receiptBox.id='renewal-total-payment';receiptBox.hidden=true;const note=d.createElement('input');note.id='renewal-total-note';note.maxLength=200;const nl=text('label','本次补收说明（必填，最多200字）');nl.append(note);receiptBox.append(cl,nl);
 const submit=text('button','确认累计续单最终时长');submit.id='renewal-total-submit';submit.type='button';submit.className='primary full';let q=null,generation=0,loading=false;
 const current=()=>ownsAdjustmentView(view)&&d.contains(form);
 const locked=()=>stopped||!actor?.permissions.includes(adjustmentPermission)||!actor?.permissions.includes('dispatch.use_console')||writing||!!pending||sharedDispatchBlocked()||dispatchSending||!!dispatchCtl?.current();
 function controls(){const blocked=locked();fields.dataset.protected=String(!actor?.permissions.includes(adjustmentPermission)||!actor?.permissions.includes('dispatch.use_console')||stopped);fields.disabled=blocked;preview.disabled=blocked||loading;submit.disabled=blocked||!q||!refund.checked||!reason.value.trim()||[...reason.value.trim()].length>2000||(q&&totalMoney(q.additional_payment_yuan)>0n&&(!received.checked||!note.value.trim()||[...note.value.trim()].length>200));}
 totalFormControls=controls;
 hours.oninput=()=>{generation++;q=null;refund.checked=received.checked=false;note.value='';receiptBox.hidden=true;quoteBox.textContent='合计小时数变化，请重新预览';controls();};reason.oninput=refund.oninput=received.oninput=note.oninput=controls;
 preview.onclick=run(async()=>{
  if(locked()||!current())return;const target=hours.value,gen=++generation;q=null;refund.checked=received.checked=false;note.value='';receiptBox.hidden=true;controls();if(!totalHours(target))throw new Error('请输入0或最多9位的规范整小时数');loading=true;controls();
  try{const result=await adjustmentAPI('orders/'+encodeURIComponent(o.order_no)+'/renewal-total-preview/',{target_hours:target});if(!current()||gen!==generation)return;
   if(!result||result.root_order_no!==o.order_no||String(result.actor_id)!==String(actor?.id)||result.target_hours!==target||typeof result.can_submit!=='boolean')throw new Error('累计预览身份不匹配');
   if(!result.can_submit){quoteBox.textContent=result.block_reason||'来源或服务资格不完整，不可提交';return;}
   validateTotalQuote(result,o.order_no,target,actor.id);
   if(result.current_hours!==initial.current_hours||result.root_hours!==initial.root_hours||result.current_renewal_amount_yuan!==initial.current_renewal_amount_yuan||result.recorded_received_amount_yuan!==initial.recorded_received_amount_yuan||result.pending_refund_before_yuan!==initial.pending_refund_before_yuan)throw new Error('当前详情已变化，请重新查询原单');
   quoteBox.replaceChildren(text('p','原单 '+result.root_hours+' 小时（保留不变）；续单 '+result.current_hours+' → '+result.target_hours+' 小时'),text('p','续单有效金额 '+orderMoney(result.current_renewal_amount_yuan)+' → '+orderMoney(result.target_renewal_amount_yuan)+'（变化 ¥'+result.amount_delta_yuan+'）'),text('p','续单原始实收 '+orderMoney(result.recorded_received_amount_yuan)+' · 需另补款 '+orderMoney(result.additional_payment_yuan)),text('p','待线下退款 '+orderMoney(result.pending_refund_before_yuan)+' → '+orderMoney(result.pending_refund_after_yuan)+'（变化 ¥'+result.pending_refund_delta_yuan+'）；本操作不实际退款、不自动转账。'));
   const allocations=text('ul','');result.allocations.forEach(a=>allocations.append(text('li',(a.kind==='new'?'新增购买（尚未建单）':a.renewal_order_no)+' · '+a.current_hours+' → '+a.target_hours+' 小时 · '+orderMoney(a.current_amount_yuan)+' → '+orderMoney(a.target_amount_yuan))));quoteBox.append(allocations);renderWageChanges(result.wage_changes,quoteBox);receiptBox.hidden=totalMoney(result.additional_payment_yuan)===0n;q=result;
  }catch(e){if(current()&&gen===generation){quoteBox.textContent='累计预览未确认：'+e.message;notice(e.message,true,view);}}
  finally{loading=false;controls();}
 });
 submit.onclick=run(async()=>{
  if(locked()||!current())throw new Error('请先核实原操作或重新查询详情');controls();if(submit.disabled||!q||q.target_hours!==hours.value)throw new Error('请重新预览并完成原因、退款及必要补收确认');
  const snapshot=JSON.parse(JSON.stringify(q)),why=reason.value.trim(),positive=totalMoney(q.additional_payment_yuan)>0n,receiptNote=positive?note.value.trim():'';
  if(!root.confirm('原单 '+o.order_no+' 保留不变；全部续单最终 '+snapshot.target_hours+' 小时（不是新增量）。需另补款 '+orderMoney(snapshot.additional_payment_yuan)+'；待线下退款 '+orderMoney(snapshot.pending_refund_after_yuan)+'。不自动转账，确认？'))return;
  writing=true;pendingControls();dispatchControls();controls();
  try{await identity(adjustmentPermission);allow('dispatch.use_console');if(!current()||!q||snapshot.quote_version!==q.quote_version||hours.value!==snapshot.target_hours)throw new Error('页面或预览已变化，尚未提交');
   guardTotalStorage(null);const operation_id=root.crypto.randomUUID(),p={action:totalAction,actor_id:String(actor.id),root_order_no:o.order_no,operation_id,preview:snapshot,payload:{operation_id,target_hours:snapshot.target_hours,quote_version:snapshot.quote_version,reason:why,service_unperformed_confirmed:true,refund_unpaid_confirmed:true,received:positive,received_amount_yuan:snapshot.additional_payment_yuan,receipt_note:receiptNote}};
   const path=totalIntent(p);savePending(p);const result=await adjustmentAPI(path,p.payload);await verifyTotal(p,result,view);
  }catch(e){notice((pending?'累计操作结果未知，已保留原账号、原单、UUID及完整请求；请查询原操作，不要换号。':'尚未提交累计调整：')+e.message,true,view);}
  finally{writing=false;pendingControls();dispatchControls();controls();}
 });
 form.onsubmit=e=>{e.preventDefault();submit.click();};fields.append(label,preview,quoteBox,why,rl,receiptBox,submit);form.append(fields);section.append(form);controls();
}

function renderOrderHistory(o,box){
 const hasRecords=renderAdjustmentRecords(o,box),renewals=o.renewal_summary?.renewals;
 if(!hasRecords&&Array.isArray(renewals)&&renewals.length){
  const section=text('section','');section.className='order-detail-section';section.append(text('h4','关联续单'));
  const list=text('ol','');list.className='order-timeline';
  renewals.forEach(row=>{if(!row||typeof row!=='object')return;const item=text('li','');item.append(text('strong',orderValue(row.order_no)),text('p',orderMoney(row.amount_yuan)+' · 追加 '+orderValue(row.booked_hours)+' 小时'));list.append(item);});section.append(list);box.append(section);
 }
 const section=text('section','');section.className='order-detail-section';section.append(text('h4','状态记录'));
 if(!Array.isArray(o.logs)||!o.logs.length)section.append(text('p','暂无状态记录'));
 else {const list=text('ol','');list.className='order-timeline';o.logs.forEach(row=>{if(!row||typeof row!=='object')return;const item=text('li','');item.append(text('time',orderTime(row.created_at)),text('p',orderValue(row.reason)));list.append(item);});section.append(list);}
 box.append(section);
}
function renderDispatchDetail(o){
 if(o.fulfillment_mode==='targeted'&&o.source==='staff')return renderTargetedDetail(o);
 const box=$('detail-content');box.replaceChildren(text('h3','订单 '+o.order_no+' · '+o.status));
 box.firstChild.className='order-detail-heading';renderOrderFields(o,box);renderCompletion(o,box);
 if(actor?.permissions.includes('dispatch.use_console')&&o.source==='staff'){
  if(o.order_type!=='renewal'&&actor.permissions.includes(adjustmentPermission))renderTotal(o,box);else renderRenewal(o,box);
  const form=d.createElement('form');form.dataset.operationForm='true';const fields=d.createElement('fieldset');fields.dataset.protected=String(o.can_cancel_dispatch!==true);
  const why=text('p',o.can_cancel_dispatch===true?'可申请取消，提交时由服务端再次校验资格。':(o.cancel_block_reason||'无法确认取消资格，请刷新详情或联系管理员。'));
  const label=text('label','取消原因（必填，1–200字）'),reason=d.createElement('textarea');reason.id='dispatch-cancel-reason';reason.required=true;reason.maxLength=200;label.append(reason);
  const button=text('button','确认取消订单');button.type='button';button.id='dispatch-cancel-submit';
  button.onclick=run(async()=>{
   if(writing||customBlocked()||pending||dispatchSending||dispatchCtl?.current())throw new Error('原操作正在处理或结果未知，请先查询原操作');
   allow('dispatch.use_console');if(o.can_cancel_dispatch!==true||dispatchDetailNumber!==o.order_no)throw new Error('该订单当前不可取消，请刷新详情');
   const value=reason.value.trim();if(!value||[...value].length>200)throw new Error('请填写1至200字的取消原因');
   if(!root.confirm('确认取消订单 '+o.order_no+'？\n原因：'+value+'\n仅取消订单，不自动退款；线下款另行处理'))return;
   await operate('dispatch.cancel_order','dispatch/orders/'+encodeURIComponent(o.order_no)+'/cancel/',{reason:value},'dispatch.use_console',true,{order_no:o.order_no});
   notice('取消已核实：'+o.order_no+'。仅取消订单，不自动退款；线下款另行处理');
  });
  fields.append(why,text('p','仅取消订单，不自动退款；线下款另行处理'),label,button);form.append(fields);box.append(form);
 }else box.append(text('p',o.cancel_block_reason||'此入口仅处理客服线下派单；其他订单请走原流程。'));
 if(o.content_mode==='custom')renderOfflineRefund(o,box);renderOrderHistory(o,box);pendingControls();
}
async function loadDispatchDetail(number){
 allow('dispatch.use_console');const gen=++dispatchDetailGeneration;dispatchDetailNumber=number;
 $('detail-content').replaceChildren(text('p','正在加载订单 '+number+'…'));showDispatchDetail();
 try{
  const detail=await dispatchAPI('orders/'+encodeURIComponent(number)+'/');
  if(gen!==dispatchDetailGeneration)return;
  if(!detail||detail.order_no!==number)throw new Error('订单详情不匹配，请重新查询');
  renderDispatchDetail(detail);
 }catch(error){
  if(gen!==dispatchDetailGeneration)return;
  $('detail-content').replaceChildren(text('p','订单详情加载失败：'+error.message));throw error;
 }
}
function validProfileNumber(value){return typeof value==='string'&&/^[1-9][0-9]{0,18}$/.test(value)&&(value.length<19||value<='9223372036854775807');}
function dispatchSearchParams(page){
 const mode=$('order-search-mode').value,value=$('order-search').value;
 if(!['q','nickname','boss_id','profile_id'].includes(mode))throw new Error('查询模式格式不正确');
 if(mode==='boss_id'&&!/^[A-Z0-9_-]{8}$/.test(value))throw new Error('小程序展示ID须为原样8位大写字母、数字、下划线或短横线');
 if(mode==='profile_id'&&!validProfileNumber(value))throw new Error('老板档案编号须为有效正整数，不接受空格、前导零或超范围编号');
 if(mode==='nickname'&&(!value.trim()||[...value.trim()].length>100))throw new Error('请输入1至100字老板昵称或称呼');
 const params=new root.URLSearchParams({search_mode:mode,source:$('order-source').value,status:$('order-status').value,mine:$('mine').checked?'1':'',page:String(page)});
 params.set(mode==='boss_id'?'boss_id':mode==='profile_id'?'boss_profile_id':'q',value);return params;
}
function dispatchBossLabel(o){
 const parts=[o.boss_nickname||o.nickname];
 if(o.boss_nickname&&o.nickname!==o.boss_nickname)parts.push('称呼 '+o.nickname);
 if(o.boss_display_id)parts.push('小程序展示ID '+o.boss_display_id);
 if(o.boss_profile_id)parts.push('老板档案编号 '+o.boss_profile_id);
 if(o.customer_number)parts.push('线下客户编号 '+o.customer_number);
 if(o.identity_conflict)parts.push('归属冲突，请按订单号人工核对');
 parts.push('订单号 '+o.order_no);return parts.join(' · ');
}
function validateDispatchOrders(data){
 if(!data||!Array.isArray(data.results)||!Number.isSafeInteger(data.count)||data.count<0||!Number.isSafeInteger(data.page)||!Number.isSafeInteger(data.pages)||data.page<1||data.pages<1||data.page>data.pages)throw new Error('订单查询分页格式不正确，请重新查询');
 for(const o of data.results){
  if(!o||['order_no','source','status','nickname','package_name','spec_name','amount_yuan','created_by'].some(k=>typeof o[k]!=='string')||!Array.isArray(o.players)||o.players.some(p=>typeof p!=='string'))throw new Error('订单查询结果格式不正确');
  if(['boss_profile_id','customer_number'].some(k=>o[k]!=null&&!validProfileNumber(o[k]))||(o.boss_display_id!=null&&(typeof o.boss_display_id!=='string'||!/^[A-Z0-9_-]{8}$/.test(o.boss_display_id)))||(o.boss_nickname!==undefined&&typeof o.boss_nickname!=='string')||(o.identity_conflict!==undefined&&typeof o.identity_conflict!=='boolean'))throw new Error('订单老板编号类型或格式不正确');
 }
}
function invalidateDispatchSearch(){
 listGeneration.dispatchOrders=(listGeneration.dispatchOrders||0)+1;dispatchOrdersPage=1;
 $('order-rows').replaceChildren();$('order-rows').setAttribute('aria-busy','false');$('page-info').textContent='';$('prev').disabled=$('next').disabled=true;
 $('order-search-state').textContent='查询条件已变化，请重新查询';
 $('order-search').placeholder=({q:'搜索订单号或老板昵称',nickname:'输入老板昵称或线下称呼',boss_id:'输入小程序我的页8位大写ID',profile_id:'输入老板档案编号，不是线下客户编号'})[$('order-search-mode').value];
}
async function loadDispatchOrders(page=1){
 allow('dispatch.use_console');const gen=(listGeneration.dispatchOrders||0)+1;listGeneration.dispatchOrders=gen;
 const box=$('order-rows');box.replaceChildren();box.setAttribute('aria-busy','true');$('page-info').textContent='';$('prev').disabled=$('next').disabled=true;
 $('order-search-state').textContent='正在查询…';
 try{
 const params=dispatchSearchParams(page),data=await dispatchAPI('orders/?'+params);if(gen!==listGeneration.dispatchOrders)return;validateDispatchOrders(data);
 dispatchOrdersPage=data.page;
 data.results.forEach(o=>{
  const tr=d.createElement('tr'),boss=text('td',''),product=text('td',''),payment=text('td',''),status=text('td',''),creator=text('td','');
  boss.append(text('strong',o.boss_nickname||o.nickname),text('small','订单号 '+o.order_no));
  if(o.boss_nickname&&o.nickname!==o.boss_nickname)boss.append(text('small','称呼 '+o.nickname));
  if(o.boss_display_id)boss.append(text('small','小程序展示ID '+o.boss_display_id));
  if(o.boss_profile_id)boss.append(text('small','老板档案编号 '+o.boss_profile_id));
  if(o.customer_number)boss.append(text('small','线下客户编号 '+o.customer_number));
  if(o.identity_conflict){const warning=text('small','归属冲突，请按订单号人工核对');warning.className='identity-warning';boss.append(warning);}
  product.append(text('strong',o.content_mode==='custom'?o.service_name:o.package_name),text('small',o.content_mode==='custom'?'本单自定义':o.spec_name||'默认规格'),text('small',o.content_mode==='custom'?(o.billing_unit==='order'?'保底按单':'原购 '+orderValue(o.purchased_hours)+' 小时'):'预约 '+(o.hours??'未知')+' 小时 / 份（记录值）'));if(o.content_mode==='custom'&&o.fulfillment_mode==='targeted')product.append(text('small',customTargetNames(o)));
  payment.className='order-money';payment.append(text('strong',orderMoney(o.amount_yuan)),text('small',orderSource(o.source)),text('small',o.paid?'已记收款':'未记收款'));
  const badge=text('span',o.status);badge.className='order-status-badge';status.append(badge,text('small',o.players.join('、')||'等待接单'));
  creator.append(text('span',o.created_by),text('small',orderTime(o.created_at)));tr.append(boss,product,payment,status,creator);
  const td=d.createElement('td'),b=text('button','详情');td.className='order-row-actions';b.setAttribute('aria-label','查看'+dispatchBossLabel(o)+'详情');b.onclick=run(()=>loadDispatchDetail(o.order_no));td.append(b);
  if(o.source==='staff'){const cancel=text('button','取消…');cancel.dataset.dispatchCancelOpen='true';cancel.disabled=!['待接单','待开打'].includes(o.status);cancel.title=cancel.disabled?'仅支持未开打订单；已取消订单不会再次取消。具体原因请查看详情。':'先查看服务端取消资格与原因，不会直接取消';cancel.onclick=run(()=>loadDispatchDetail(o.order_no));td.append(cancel);}
  tr.append(td);box.append(tr);
 });
 if(!data.results.length){const td=text('td','没有符合条件的订单');td.colSpan=6;const tr=d.createElement('tr');tr.append(td);box.append(tr);}
 $('page-info').textContent='共 '+data.count+' 单 · '+data.page+'/'+data.pages+' 页';
 $('order-search-state').textContent='查询完成；结果已按所选来源、状态和发单人筛选';
 $('prev').disabled=data.page<=1;$('next').disabled=data.page>=data.pages;$('prev').onclick=run(()=>loadDispatchOrders(data.page-1));$('next').onclick=run(()=>loadDispatchOrders(data.page+1));
 }catch(error){if(gen!==listGeneration.dispatchOrders)return;box.replaceChildren();$('order-search-state').textContent='查询失败：'+error.message;throw error;}
 finally{if(gen===listGeneration.dispatchOrders)box.setAttribute('aria-busy','false');}
}
function installDispatch(){
 ['order-search-mode','order-source','order-status','mine'].forEach(id=>$(id).onchange=invalidateDispatchSearch);
 $('order-search').oninput=invalidateDispatchSearch;
 $('order-search').onkeydown=e=>{if(e.key==='Enter')run(()=>loadDispatchOrders())(e);};
 const key='staff-dispatch-'+d.body.dataset.actor;
 dispatchCtl=submissionController({load:()=>{try{const raw=root.sessionStorage.getItem(key);if(raw===null)return null;const data=JSON.parse(raw);return data&&validUUID(data.request_key)?data:{request_key:'',corrupt:true};}catch(_){return {request_key:'',corrupt:true};}},save:p=>p?root.sessionStorage.setItem(key,JSON.stringify(p)):root.sessionStorage.removeItem(key),send:async p=>{await identity('dispatch.use_console');return dispatchAPI('orders/',p);},query:async k=>{if(!validUUID(k))throw new Error('本地派单操作号损坏，请联系管理员核实，不会重发或更换新键');await identity('dispatch.use_console');return dispatchAPI('submissions/'+encodeURIComponent(k)+'/');}});
 $('customer-search').oninput=()=>{if(pickerEditable())clearCustomer();};
 $('change-customer').onclick=()=>{if(!pickerEditable())return;clearCustomer();$('customer-search').focus();};
 $('search-customer').onclick=run(searchCustomers);
 installPickerKeyboard('customer-search','customer-results',searchCustomers,()=>{customerGeneration++;closePicker('customer-search','customer-results');});
 $('show-new').onclick=()=>{if(!pickerEditable())return;const opening=$('new-customer').hidden;if(opening)clearCustomer();$('new-customer').hidden=!opening;$('new-name').value=$('customer-search').value;};
 let customerSaving=false;
 $('save-customer').onclick=run(async()=>{if(customerSaving)return;if(pending||dispatchCtl.current())throw new Error('请先核实原操作');const nickname=required('new-name','老板称呼'),note=$('new-note').value.trim();customerSaving=true;$('save-customer').disabled=true;try{await identity('dispatch.use_console');const found=await dispatchAPI('customers/?q='+encodeURIComponent(nickname));if(found.results.some(c=>c.nickname===nickname)&&!root.confirm('已有同名客户，确认是另一位老板才新建。'))return;const c=await operate('dispatch.create_customer','dispatch/customers/',{nickname,note},'dispatch.use_console',true);customerComplete(customerResult(c));}catch(e){notice('客户创建未确认；若保留原操作号，请查询原操作，不要重复新建。'+e.message,true);}finally{customerSaving=false;$('save-customer').disabled=false;}});
 $('package').onchange=packageChange;['spec','hours','game-id','boss-note'].forEach(id=>$(id).oninput=$(id).onchange=invalidateQuote);['receipt-note','received'].forEach(id=>$(id).oninput=dispatchControls);
 $('quote').onclick=run(async()=>{
  if(!pickerEditable()||$('quote').disabled)return;
  invalidateQuote();const body=dispatchPayload(),gen=quoteGeneration,targeted=targetedMode();$('quote').disabled=true;
  try{
   const r=await dispatchAPI(targeted?'targeted/quote/':'quote/',body);
   if(gen!==quoteGeneration||JSON.stringify(body)!==JSON.stringify(dispatchPayload()))return;
   if(!targeted){validateCatalogQuote(r,body);renderCatalogSettlement(r);}
   quoted=r;quoteBody=JSON.stringify(body);$('amount').textContent='¥'+r.total_amount_yuan;$('quote-summary').textContent=r.required_players+' 人 · '+(r.hours??body.hours)+' 小时 / 份 · 线下收款';$('received').checked=false;dispatchControls();
  }catch(e){if(gen!==quoteGeneration)return;invalidateQuote();$('quote-summary').textContent='核价预览未完成，请重试并重新确认';throw e;}
  finally{$('quote').disabled=false;}
 });
 $('publish').onclick=run(async()=>{
  if(targetedMode())return publishTargeted();if(dispatchSending)return;if(writing||pending||dispatchCtl?.current())throw new Error('请先核实原操作');
  const body=dispatchPayload();if(!quoted||quoteBody!==JSON.stringify(body))throw new Error('请重新核价');validateCatalogQuote(quoted,body);
  if(!$('received').checked||!$('receipt-note').value.trim())throw new Error('请核实收款并填写记录');
  if(!root.confirm('为「'+selectedCustomer.nickname+'」派单，总额 ¥'+quoted.total_amount_yuan+'。确认已线下收款？不会扣钻石。\n'+[...$('settlement-preview').querySelectorAll('p,li')].map(n=>n.textContent).join('\n')))return;
  dispatchSending=true;dispatchControls();
  try{dispatchComplete(await dispatchCtl.submit({...body,quote_version:quoted.quote_version,received:true,receipt_note:$('receipt-note').value.trim(),request_key:root.crypto.randomUUID()}));}
  catch(e){if(e.status===409&&!stopped&&!dispatchCtl.current()){invalidateQuote();throw new Error('报价或商品配置已失效，请重新核价预览并确认预计工资。仅重核派单信息，原线下款无需重收。'+e.message);}throw e;}
  finally{dispatchSending=false;dispatchControls();}
 });
 $('check-submission').onclick=run(async()=>{if(dispatchSending)return;dispatchSending=true;dispatchControls();try{dispatchComplete(await dispatchCtl.check());}finally{dispatchSending=false;dispatchControls();}});
 $('refresh-orders').onclick=run(()=>loadDispatchOrders());installDetailDialog();dispatchControls();
}

const permissionNames={'staff_console.access_console':'登录工作台','staff_console.manage_accounts':'账号管理','staff_console.view_audit':'全员审计','dispatch.use_console':'派单','staff_console.credit_boss':'老板加钻','staff_console.debit_boss':'老板扣钻','staff_console.review_applications':'身份申请审核','staff_console.review_updates':'资料变更审核','staff_console.fine_player':'鱼干罚款','staff_console.replace_roster':'订单换人','staff_console.adjust_renewals':'调整续单时长','staff_console.remove_players':'移除 / 恢复陪玩（独立授权）'};
function permissionChoices(box,selected=[]){box.replaceChildren();const names=[...new Set([...Object.keys(permissionNames),...selected])];names.forEach(permission=>{const label=text('label',permissionNames[permission]||permission);label.className='check';const checkbox=d.createElement('input');checkbox.type='checkbox';checkbox.value=permission;checkbox.checked=selected.includes(permission);checkbox.disabled=!actor.permissions.includes(permission);label.prepend(checkbox);box.append(label);});}
const checkedPermissions=box=>[...box.querySelectorAll('input[type=checkbox]:checked')].map(n=>n.value);
async function loadAccounts(page=1){allow('staff_console.manage_accounts');const gen=(listGeneration.accounts||0)+1;listGeneration.accounts=gen;const data=await api('accounts/?page='+page);if(gen!==listGeneration.accounts)return;const box=$('account-rows');box.replaceChildren();data.results.forEach(row=>{const card=text('article','');card.className='card';card.append(text('h2',row.display_name+' · '+row.username+' · #'+row.id),text('p',row.enabled?'账号已启用':'账号已停用'));const form=d.createElement('form');form.dataset.operationForm='true';const fields=d.createElement('fieldset');const protectedAccount=String(row.id)===String(actor.id)||row.is_superuser===true;if(protectedAccount)fields.dataset.protected='true';const choices=d.createElement('div');choices.className='permission-choices';permissionChoices(choices,row.permissions);const status=text('button',row.enabled?'停用账号':'启用账号'),grant=text('button','保存逐项权限'),reset=text('button','重置密码');status.dataset.accountStatus='true';grant.dataset.accountPermissions='true';reset.dataset.accountReset='true';[status,grant,reset].forEach(b=>b.type='button');const password=d.createElement('input');password.type='password';password.autocomplete='new-password';const label=text('label','新密码（仅安全请求传输）');label.append(password);fields.append(choices,grant,status,label,reset);form.append(fields);card.append(form);if(protectedAccount)card.append(text('p','本人 / 超级用户账号不可在此修改。请使用改密入口或由授权管理员处理。'));
 const write=async(action,suffix,payload)=>{if(protectedAccount)throw new Error('不能修改本人或超级用户');await operate(action,'accounts/'+encodeURIComponent(row.id)+'/'+suffix+'/',payload,'staff_console.manage_accounts');notice('账号操作已完成：'+row.username);await loadAccounts(page);};
 status.onclick=run(async()=>{if(root.confirm('确认'+(row.enabled?'停用':'启用')+'账号 '+row.username+'？'))await write('account_status','status',{enabled:!row.enabled});});
 grant.onclick=run(async()=>{if(root.confirm('确认更新账号 '+row.username+' 的独立权限？'))await write('account_permissions','permissions',{permissions:checkedPermissions(choices)});});
 reset.onclick=run(async()=>{if(!password.value)throw new Error('请填写新密码');if(!root.confirm('确认重置 '+row.username+' 的密码？'))return;const secret=password.value;password.value='';try{await write('account_reset_password','reset-password',{password:secret});}finally{password.value='';}});box.append(card);});if(!data.results.length)box.append(text('p','暂无客服账号'));pager('accounts-pager',data,p=>loadAccounts(p));pendingControls();}
function installAccounts(){permissionChoices($('account-permission-choices'));$('accounts-refresh').onclick=run(()=>loadAccounts());$('account-create').onsubmit=run(async()=>{const username=literal('account-username','用户名'),display_name=required('account-display','显示姓名'),secret=$('account-password').value;if(!secret)throw new Error('请填写初始密码');if(!root.confirm('确认开通独立客服账号 '+username+'？'))return;const payload={username,display_name,password:secret,enabled:$('account-enabled').checked,permissions:checkedPermissions($('account-permission-choices'))};$('account-password').value='';try{await operate('account_create','accounts/',payload,'staff_console.manage_accounts');notice('客服账号已创建：'+username);await loadAccounts();}finally{$('account-password').value='';}});}
function privateLink(url,label='查看私有凭证'){if(typeof url!=='string'||!/^\/staff\/api\/evidence\/[0-9a-f-]+\/file\/$/i.test(url))return null;const link=text('a',label);link.href=url;link.target='_blank';link.rel='noopener';return link;}
async function loadAudit(page=1){const gen=(listGeneration.audit||0)+1;listGeneration.audit=gen;const data=await api('audit/?page='+page);if(gen!==listGeneration.audit)return;$('audit-scope').textContent=actor.permissions.includes('staff_console.view_audit')?'全员操作记录（已授权）':'本人操作记录（服务端按操作人过滤）';const box=$('audit-rows');box.replaceChildren();data.results.forEach(row=>{const card=text('article','');card.className='card';card.append(text('h2',(row.action||'操作')+' · '+(row.actor_name||row.actor_display_name||'')+' · '+(row.created_at||'')),text('p',row.reason||''));const details=d.createElement('details');details.append(text('summary','操作号、前后值与完整记录'),text('pre',jsonText(row)));card.append(details);(row.evidence||row.evidences||[]).forEach(e=>{const link=privateLink(e.file_url);if(link)card.append(link);});box.append(card);});if(!data.results.length)box.append(text('p','暂无操作记录'));pager('audit-pager',data,p=>loadAudit(p));}
function installPassword(){
 $('password-change-form').onsubmit=run(async()=>{
  const current_password=$('current-password').value,new_password=$('new-password').value;
  if(!current_password||new_password.length<8||new_password.length>1024)throw new Error('请填写当前密码和至少8位的新密码');
  if(new_password!==$('confirm-password').value)throw new Error('两次新密码不一致');
  if(!root.confirm('确认修改本人密码？其他旧会话将失效。'))return;
  ['current-password','new-password','confirm-password'].forEach(id=>$(id).value='');
  try{await operate('account.change-password','password/change/',{current_password,new_password},'staff_console.access_console');notice('密码已修改，当前登录已保留，其他旧会话已失效。');}
  finally{['current-password','new-password','confirm-password'].forEach(id=>$(id).value='');}
 });
}
let targetedListings=[],targetedGeneration=0;
const targetedMode=()=>$('dispatch-mode')?.value==='targeted';
const targetedActions=['dispatch.create_targeted','dispatch.cancel_targeted','dispatch.complete_offline_refund'];
const isTargetedPending=()=>pending&&targetedActions.includes(pending.action);
function targetedPendingControls(){
 for(const id of ['retry-targeted-operation','detail-retry-targeted-operation'])if($(id)){$(id).hidden=!isTargetedPending();$(id).disabled=writing;}
 if($('recover-operation'))$('recover-operation').disabled=writing;
}
function targetedPayload(){
 if(!selectedCustomer)throw new Error('请先选择老板');
 const listing=targetedListings.find(x=>String(x.id)===$('target-listing').value);
 if(!listing?.available||String(listing.player_id)!==$ ('target-player').value)throw new Error('请选择该陪玩的有效上架服务');
 const hours=$('hours').value;if(!/^[1-9][0-9]*$/.test(hours)||Number(hours)>24)throw new Error('时长必须为1–24小时');
 return {customer_ref:selectedCustomer.ref,listing_id:listing.id,hours:Number(hours),game_id:$('game-id').value.trim(),boss_note:$('boss-note').value.trim()};
}
let targetSearchTimer=null;
function clearTargetPlayer(){root.clearTimeout(targetSearchTimer);targetedGeneration++;$('target-player-state').textContent='输入陪玩姓名后，从候选中选择';$('target-player').replaceChildren(new root.Option('请搜索并选择陪玩',''));closePicker('target-player-query','target-player-results');$('target-player-pager').hidden=true;$('change-target-player').hidden=true;targetedListings=[];$('target-listing').replaceChildren(new root.Option('先选择陪玩',''));invalidateQuote();}
async function searchTargetPlayers(page=1){
 if(!pickerEditable()||!targetedMode()||$('target-player-query').dataset.composing==='true')return;
 clearTargetPlayer();const q=$('target-player-query').value,gen=++targetedGeneration,box=$('target-player-results');
 if(!q.trim()){$('target-player-state').textContent='输入陪玩姓名后，从候选中选择';return;}
 $('target-player-state').textContent='搜索中…';box.setAttribute('aria-busy','true');
 const current=()=>gen===targetedGeneration&&q===$('target-player-query').value&&pickerEditable();
 try{
  const result=await dispatchAPI('targeted/players/?q='+encodeURIComponent(q)+'&page='+page);if(!current())return;
  box.hidden=!result.results.length;$('target-player-query').setAttribute('aria-expanded',String(!box.hidden));
  result.results.forEach((p,i)=>{
   const label=p.name+' · #'+p.id,b=pickerOption('target-player-query',gen,i,label);
   $('target-player').append(new root.Option(label,String(p.id)));
   b.onclick=()=>{if(!current()||box.hidden)return;$('target-player').value=String(p.id);$('target-player-query').value=label;closePicker('target-player-query','target-player-results');$('target-player-pager').hidden=true;$('change-target-player').hidden=false;$('target-player-state').textContent='已选择 '+label;$('target-player').dispatchEvent(new root.Event('change'));};box.append(b);
  });
  $('target-player-state').textContent=result.results.length?'请选择陪玩，不能仅填写姓名':'没有符合条件的陪玩，请更换关键词';
  $('target-player-pager').hidden=result.pages<=1;pager('target-player-pager',result,p=>{if(current())return searchTargetPlayers(p);});
 }catch(e){if(current())$('target-player-state').textContent='搜索失败：'+e.message+'；请重试';}
 finally{if(gen===targetedGeneration)box.setAttribute('aria-busy','false');}
}
function installTargeted(){
 $('dispatch-mode').onchange=()=>{if(!pickerEditable())return;clearTargetPlayer();$('target-player-query').value='';$('targeted-selection').hidden=!targetedMode();['package','spec'].forEach(id=>$(id).closest('label').hidden=targetedMode());$('players').textContent=targetedMode()?'1人 · 专属本人邀请':'由商品确定';$('hours').disabled=false;$('hours').max=24;$('hours-hint').textContent='1–24小时';};
 $('target-player-query').oninput=e=>{if(!pickerEditable())return;clearTargetPlayer();if(e?.isComposing||$('target-player-query').dataset.composing==='true')return;targetSearchTimer=root.setTimeout(()=>run(()=>searchTargetPlayers())(),180);};
 $('change-target-player').onclick=()=>{if(!pickerEditable())return;clearTargetPlayer();$('target-player-query').value='';$('target-player-query').focus();};
 $('target-player-search').onclick=run(()=>searchTargetPlayers());
 installPickerKeyboard('target-player-query','target-player-results',()=>searchTargetPlayers(),()=>{root.clearTimeout(targetSearchTimer);if(!$('target-player').value)targetedGeneration++;closePicker('target-player-query','target-player-results');$('target-player-pager').hidden=true;});
 $('target-player').onchange=run(async()=>{
  if(!pickerEditable()||!targetedMode())return;
  root.clearTimeout(targetSearchTimer);const id=$('target-player').value,gen=++targetedGeneration;
  targetedListings=[];$('target-listing').replaceChildren(new root.Option(id?'正在核对服务':'先选择陪玩',''));invalidateQuote();
  closePicker('target-player-query','target-player-results');$('target-player-pager').hidden=true;if(!id)return;
  const label=$('target-player').selectedOptions[0].textContent;$('target-player-query').value=label;$('change-target-player').hidden=false;$('target-player-state').textContent='已选择 '+label;
  const current=()=>gen===targetedGeneration&&id===$('target-player').value&&pickerEditable()&&targetedMode();
  try{
   const result=await dispatchAPI('targeted/listings/?player_id='+encodeURIComponent(id));if(!current())return;
   targetedListings=result.results;$('target-listing').replaceChildren(new root.Option(result.results.length?'请选择有效服务':'该陪玩暂无上架服务，请更换陪玩',''));
   result.results.forEach(s=>{const o=new root.Option(s.package_name+' / '+s.spec_name+' · ¥'+s.unit_price_yuan+'/小时'+(s.available?'':' · '+s.unavailable_reason),String(s.id));o.disabled=!s.available;$('target-listing').append(o);});
  }catch(e){if(current())$('target-listing').replaceChildren(new root.Option('服务加载失败：'+e.message+'；重选陪玩重试',''));}
 });
 $('target-listing').onchange=invalidateQuote;
 $('retry-targeted-operation').onclick=run(async()=>{if(!isTargetedPending()||writing)return;await sendTargeted(pending,false);});
 $('detail-retry-targeted-operation').onclick=$('retry-targeted-operation').onclick;
}
async function publishTargeted(){
 if(writing||customBlocked()||pending||dispatchSending||dispatchCtl?.current())throw new Error('先核实原操作');
 const body=targetedPayload();if(!quoted||quoteBody!==JSON.stringify(body))throw new Error('请重新核价');
 const receipt_note=required('receipt-note','收款记录');if(!$('received').checked)throw new Error('请确认已线下收款');
 if(!root.confirm('确认已为「'+selectedCustomer.nickname+'」收到 ¥'+quoted.total_amount_yuan+'？只邀请所选陪玩本人，不自动接单或开打。'))return;
 const key=root.crypto.randomUUID();
 await startTargeted('dispatch.create_targeted','dispatch/targeted/orders/',{...body,quote_version:quoted.quote_version,received:true,receipt_note,request_key:key},null,key);
}
function targetedDetailView(){return {number:dispatchDetailNumber,generation:dispatchDetailGeneration,panel:panelGeneration};}
async function startTargeted(action,path,payload,number,key=root.crypto.randomUUID()){
 if(writing||customBlocked()||pending||dispatchSending||dispatchCtl?.current())throw new Error('原操作待核实');
 const view=targetedDetailView();
 writing=true;pendingControls();dispatchControls();
 let p;
 try{await identity('dispatch.use_console');
  p={action,path,payload:{...payload,operation_id:key},operation_id:key,actor_id:String(actor.id),order_no:number};
  savePending(p);
 }catch(e){writing=false;pendingControls();dispatchControls();throw e;}
 writing=false;await sendTargeted(p,true,view);
}
async function sendTargeted(p,first,view=targetedDetailView()){
 if(writing)throw new Error('请求进行中');writing=true;pendingControls();dispatchControls();
 try{
  await identity('dispatch.use_console');if(pending!==p||p.actor_id!==String(actor.id))throw new Error('原操作身份不一致');
  let result;
  try{result=await api(p.path,p.payload,true);}catch(e){
   // Only a definitive response from this FIRST request resolves that intent.
   // An unknown/retry 404/409 never resolves the original transaction.
   if(first&&[400,409,422].includes(e.status)&&!stopped){savePending(null);invalidateQuote();throw e;}
   throw new Error('结果未知，已保留原操作号、原请求；请查询原操作或按原键重试。');
  }
  await finishTargeted(p,result,view);
 }finally{writing=false;pendingControls();dispatchControls();}
}
async function recoverTargeted(){
 if(writing)throw new Error('原请求进行中，请稍后查询');const p=pending,view=targetedDetailView();
 await identity('dispatch.use_console');
 const receipt=await api('operations/'+encodeURIComponent(p.operation_id)+'/');
 if(pending!==p||receipt.operation_id!==p.operation_id||String(receipt.actor_id)!==p.actor_id||receipt.action!==p.action||receipt.status!=='succeeded')throw new Error('原操作身份或业务不匹配，仍保留未知状态');
 if(p.order_no&&receipt.target_id!==p.order_no)throw new Error('原订单不匹配');
 await finishTargeted(p,receipt.result?.body,view);
}
async function finishTargeted(p,result,view){
 if(!result?.order_no||p.order_no&&result.order_no!==p.order_no)throw new Error('回包缺少原订单，结果未知');
 if(p.action==='dispatch.create_targeted'&&(result.operation_id!==p.operation_id||String(result.actor_id)!==p.actor_id))throw new Error('创建回包归属不一致');
 if(p.action==='dispatch.cancel_targeted'&&(result.status!=='已取消'||!result.offline_refund))throw new Error('取消结果未知');
 if(p.action==='dispatch.complete_offline_refund'&&(result.offline_refund?.status!=='completed'||result.offline_refund.operation_id!==p.operation_id))throw new Error('登记结果未知');
 // Business readback must propagate failure independently of modal lifetime.
 const current=await dispatchAPI('orders/'+encodeURIComponent(result.order_no)+'/');
 if(!current||current.order_no!==result.order_no)throw new Error('订单详情不匹配，仍保留原操作');
 if(pending!==p||stopped||p.actor_id!==String(actor?.id))throw new Error('迟到响应或原操作身份已变化');
 allow('dispatch.use_console');
 // A completed operation may verify in the background, never acquire a newer view.
 if(view.generation===dispatchDetailGeneration&&view.number===dispatchDetailNumber&&view.panel===panelGeneration&&
  (view.number===current.order_no&&!$('detail-dialog').hidden||p.action==='dispatch.create_targeted'&&view.number===null)){
  dispatchDetailGeneration++;dispatchDetailNumber=current.order_no;renderDispatchDetail(current);showDispatchDetail();
 }
 savePending(null);invalidateQuote();$('receipt-note').value='';
 notice('已核实：'+result.order_no+(p.action==='dispatch.create_targeted'?' · 专属邀请已创建，等待本人接受':p.action==='dispatch.cancel_targeted'?' · 已取消，线下退款待人工处理':' · 已登记人工全额退线下款，系统未执行转账'));
 await loadDispatchOrders(dispatchOrdersPage);
}
function renderTargetedDetail(o){
 const box=$('detail-content');box.replaceChildren(text('h3','专属订单 '+o.order_no+' · '+o.status));
 box.firstChild.className='order-detail-heading';renderOrderFields(o,box);renderCompletion(o,box);
 if(actor?.permissions.includes('dispatch.use_console')&&o.source==='staff'){
  if(o.order_type!=='renewal'&&actor.permissions.includes(adjustmentPermission))renderTotal(o,box);else renderRenewal(o,box);
 }
 if(o.content_mode!=='custom')box.append(orderFacts('专属服务',[['目标陪玩',o.target_player],['上架服务编号',o.listing_id]]));
 if(o.can_cancel_targeted===true){
  const form=d.createElement('form');form.dataset.operationForm='true';const fields=d.createElement('fieldset');
  const label=text('label','取消原因'),reason=d.createElement('textarea');reason.id='targeted-cancel-reason';reason.maxLength=200;label.append(reason);
  const b=text('button','确认取消专属单');b.type='button';b.id='targeted-cancel-submit';b.onclick=run(async()=>{const value=required('targeted-cancel-reason','原因');if(dispatchDetailNumber!==o.order_no)throw new Error('详情已变化');if(!root.confirm('取消后仅产生全额线下退款待处理，不自动转账、不退钻。确认取消 '+o.order_no+'？'))return;await startTargeted('dispatch.cancel_targeted','dispatch/targeted/orders/'+encodeURIComponent(o.order_no)+'/cancel/',{reason:value},o.order_no);});
  fields.append(label,b);form.append(fields);box.append(form);
 }else box.append(text('p',o.targeted_cancel_block_reason||'不可取消'));
 renderOfflineRefund(o,box);renderOrderHistory(o,box);pendingControls();
}
function renderOfflineRefund(o,box){
 if(o.offline_refund){const r=o.offline_refund;box.append(orderFacts('线下退款',[
  ['退款状态',r.status==='pending'?'待人工退款':r.status==='completed'?'已登记人工退款':'状态待核实'],['退款金额',orderMoney(r.amount_yuan)],
  ['退款原因',r.reason,true],['创建时间（北京时间）',orderTime(r.created_at)],['登记客服编号',r.completed_by],
  ['登记时间（北京时间）',orderTime(r.completed_at)],['退款说明',r.note,true],['处理说明',r.notice,true]
 ]));
  if(r.status==='pending'){
   const form=d.createElement('form');form.dataset.operationForm='true';const f=d.createElement('fieldset'),label=text('label','实际退款说明'),note=d.createElement('textarea');note.id='targeted-refund-note';note.maxLength=300;label.append(note);
   const confirm=text('label','我已在线下全额退款，此操作只登记'),check=d.createElement('input');check.type='checkbox';check.id='targeted-refund-confirm';confirm.prepend(check);
   const b=text('button','登记已人工退线下款');b.type='button';b.id='targeted-refund-submit';b.onclick=run(async()=>{const value=required('targeted-refund-note','退款说明');if(!check.checked)throw new Error('请确认实际已全额退款');if(dispatchDetailNumber!==o.order_no)throw new Error('详情已变化');if(!root.confirm('确认已经实际退还 ¥'+r.amount_yuan+'？系统不会执行转账。'))return;await startTargeted('dispatch.complete_offline_refund','dispatch/targeted/orders/'+encodeURIComponent(o.order_no)+'/refund-complete/',{confirmed:true,note:value},o.order_no);});
   f.append(label,confirm,b);form.append(f);box.append(form);
  }
 }
}

/* Custom content is independent from the fulfillment mode. */
const customMode=()=>$('dispatch-content-mode')?.value==='custom';
let customOptions=null,customOptionsGeneration=0,customSelectedPlayers=[];
const customCanonical=v=>JSON.stringify(v,(_,x)=>x&&typeof x==='object'&&!Array.isArray(x)?Object.keys(x).sort().reduce((a,k)=>(a[k]=x[k],a),{}):x);
function customDecimal(value,rate=false){
 if(typeof value!=='string'||!/^(0|[1-9][0-9]*)(\.[0-9]{1,2})?$/.test(value))throw new Error('请输入最多两位小数的'+(rate?'抽成比例':'正数元金额')+'，不接受空格或科学计数');
 const parts=value.split('.'),normalized=parts[0]+'.'+(parts[1]||'').padEnd(2,'0'),amount=amountCents(normalized);
 if(rate?amount>10000n:amount<=0n)throw new Error(rate?'抽成须为0–100%':'价格须大于0');return normalized;
}
function customText(id,label,max){const value=$(id).value;if(!value.trim()||[...value].length>max)throw new Error(label+'必填，最多'+max+'字');return value;}
function customPayload(){
 if(!customOptions||!selectedCustomer)throw new Error('请读取有效配置并选择老板');
 const game=safeId($('custom-game').value),group=safeId($('custom-group').value),type=customOptions.product_types.find(t=>t.value===$('custom-product-type').value);
 if(!customOptions.game_services.some(g=>g.id===game)||!customOptions.groups.some(g=>g.id===group&&g.game_service_id===game)||!type||!['normal','fun','special','guarantee'].includes(type.value)||type.billing_unit!==(type.value==='guarantee'?'order':'hour'))throw new Error('游戏、类别或计价单位已失效，请刷新配置');
 const targeted=targetedMode(),count=targeted?customSelectedPlayers.length:Number($('custom-count').value),playerType=targeted?null:safeId($('custom-player-type').value);
 if(![1,2,3].includes(count)||!customOptions.limits.player_counts.includes(count)||(!targeted&&!customOptions.player_types.some(t=>t.id===playerType)))throw new Error('请选择1–3人及有效接单档位，指定名单不能为空');
 const hours=type.billing_unit==='order'?null:$('hours').value;if(hours!==null&&(!/^[1-9][0-9]*$/.test(hours)||Number(hours)>24))throw new Error('请选择1–24整小时');
 const template=$('custom-template').value,spec=$('custom-template-spec').value,game_id=$('game-id').value;
 if([...game_id].length>100)throw new Error('游戏 / 房间信息最多100字');
 return {customer_ref:selectedCustomer.ref,game_service_id:game,group_id:group,product_type:type.value,service_name:customText('custom-name','本单名称',80),service_content:customText('boss-note','服务内容 / 完成要求',300),fulfillment_mode:targeted?'targeted':'public',required_players:count,required_player_types:targeted?[]:[{type_id:playerType,count}],target_player_ids:targeted?customSelectedPlayers.map(p=>p.id):[],requires_escort_qualification:$('custom-escort').checked,billing_unit:type.billing_unit,hours:hours===null?null:Number(hours),unit_price_yuan:customDecimal($('custom-price').value),commission_rate:customDecimal($('custom-commission').value,true),game_id,template_package_id:template?safeId(template):null,template_spec_id:spec?safeId(spec):null};
}
function validateCustomQuote(q,body,actorId){
 const money=v=>typeof v==='string'&&/^(0|[1-9][0-9]*)\.[0-9]{2}$/.test(v),preview=q?.settlement_preview;
 if(q?.schema_version!=='staff-custom-v1'||String(q.actor_id)!==String(actorId)||typeof q.quote_version!=='string'||!q.quote_version.trim()||customCanonical(q.normalized_input)!==customCanonical(body)||q.customer?.ref!==body.customer_ref||q.service_name!==body.service_name||q.service_content!==body.service_content||q.fulfillment_mode!==body.fulfillment_mode||q.billing_unit!==body.billing_unit||q.hours!==body.hours||q.unit_price_yuan!==body.unit_price_yuan||q.commission_rate!==body.commission_rate||q.required_players!==body.required_players||!money(q.total_amount_yuan)||amountCents(q.total_amount_yuan)<=0n||!preview||!['gross_fish','commission_fish','net_fish','platform_amount_yuan'].every(k=>money(preview[k]))||!Array.isArray(preview.slots)||preview.slots.length!==body.required_players||typeof preview.allocation_note!=='string'||!preview.allocation_note.trim())throw new Error('本单报价身份、输入或结算预览不完整，请重新核价');
 const targeted=body.fulfillment_mode==='targeted',targets=q.target_players;
 if(!Array.isArray(targets)||targets.length!==body.target_player_ids.length||new Set(targets.map(p=>p?.id)).size!==targets.length||targets.some(p=>!p||!body.target_player_ids.includes(p.id)||typeof p.name!=='string'||!p.name.trim()))throw new Error('报价指定名单不匹配');
 const seen=new Set(),players=new Set();preview.slots.forEach(s=>{if(!Number.isInteger(s.slot_index)||s.slot_index<1||s.slot_index>body.required_players||seen.has(s.slot_index)||typeof s.player_name!=='string'||!['gross_fish','commission_fish','net_fish'].every(k=>money(s[k]))||(targeted?(!body.target_player_ids.includes(s.player_id)||players.has(s.player_id)):s.player_id!==null))throw new Error('结算名额预览不完整');seen.add(s.slot_index);players.add(s.player_id);});
}
function renderCustomQuote(q){
 $('amount').textContent='¥'+q.total_amount_yuan;const box=$('quote-summary'),p=q.settlement_preview;box.replaceChildren(text('p',q.customer.nickname+' · '+q.service_name),text('p',q.service_content),text('p',(q.fulfillment_mode==='targeted'?'指定邀请':'大厅公开')+' · '+q.required_players+' 人 · '+(q.billing_unit==='order'?'保底按单':q.hours+' 小时，整组小时价 ¥'+q.unit_price_yuan)),text('p','本单抽成 '+q.commission_rate+'% · 平台金额 ¥'+p.platform_amount_yuan+' · 总净收入 '+p.net_fish+' 鱼干'));
 p.slots.forEach(s=>box.append(text('p',s.player_name+' · 毛收入 '+s.gross_fish+' / 抽成 '+s.commission_fish+' / 预计净收入 '+s.net_fish+' 鱼干')));box.append(text('p',p.allocation_note));
}
async function quoteCustom(){
 const body=customPayload(),gen=++quoteGeneration,generation=epoch,actorId=String(actor.id);quoted=null;$('received').checked=false;dispatchControls();$('quote').disabled=true;
 try{const q=await dispatchAPI('custom/quote/',body);if(stopped||generation!==epoch||gen!==quoteGeneration||!customMode()||customCanonical(body)!==customCanonical(customPayload()))return;
 validateCustomQuote(q,body,actorId);quoted=q;quoteBody=JSON.stringify(body);renderCustomQuote(q);dispatchControls();
 }catch(e){if(!stopped&&generation===epoch&&gen===quoteGeneration)throw e;}
 finally{if(gen===quoteGeneration&&!stopped)$('quote').disabled=false;}
}
function customSelect(id,rows,label,key,empty=null){const select=$(id),value=select.value;select.replaceChildren();if(empty!==null)select.append(new root.Option(empty,''));rows.forEach(r=>select.append(new root.Option(label(r),String(key(r)))));if([...select.options].some(o=>o.value===value))select.value=value;}
function customGroups(){customSelect('custom-group',(customOptions?.groups||[]).filter(r=>String(r.game_service_id)===$('custom-game').value),r=>r.name,r=>r.id,'请选择类别');}
function customPresentation(){
 const custom=customMode(),targeted=targetedMode(),unit=customOptions?.product_types.find(t=>t.value===$('custom-product-type').value)?.billing_unit;
 $('custom-fields').hidden=!custom;$('targeted-selection').hidden=custom||!targeted;
 ['package','spec'].forEach(id=>$(id).closest('label').hidden=custom||targeted);
 $('players').closest('label').hidden=custom;$('boss-note').maxLength=custom?300:500;$('dispatch-note-label').textContent=custom?'服务内容 / 完成要求（必填，最多300字）':'订单备注';$('dispatch-price-hint').textContent=custom?'整组小时价只乘服务小时；保底按单。本单总额和结算预览由服务端生成，只读不可手改。':'按当前商品和规格计价，不支持手改总价。';
 $('custom-public-selection').hidden=targeted;$('custom-target-selection').hidden=!targeted;
 if(custom){$('hours').disabled=unit==='order';$('hours').closest('label').hidden=unit==='order';$('hours').max=24;$('hours-hint').textContent=unit==='order'?'保底按单，完成要求填写在服务内容中':'整组小时价只乘1–24整小时，不再乘人数';$('custom-price-label').textContent=unit==='order'?'本单价格（元）':'整组每小时价格（元，已含全部人员）';}
 else {$('hours').closest('label').hidden=false;}
 $('dispatch-mode').options[0].textContent=custom?'大厅公开接单':'普通公开派单（进入大厅）';$('dispatch-mode').options[1].textContent=custom?'指定陪玩邀请（1–3人）':'陪玩上架专属服务（本人邀请）';
}
async function loadCustomOptions(){
 const gen=++customOptionsGeneration,generation=epoch;$('custom-options-state').textContent='正在读取配置…';
 try{const result=await dispatchAPI('custom/options/');if(stopped||generation!==epoch||gen!==customOptionsGeneration)return;
 if(result?.schema_version!=='staff-custom-v1'||!['game_services','groups','product_types','player_types','templates'].every(k=>Array.isArray(result[k]))||!result.limits||JSON.stringify(result.limits.player_counts)!=='[1,2,3]')throw new Error('配置合同不完整');
 customOptions=result;customSelect('custom-game',result.game_services,r=>r.name,r=>r.id,'请选择游戏');customGroups();customSelect('custom-product-type',result.product_types,r=>r.label,r=>r.value);customSelect('custom-player-type',result.player_types,r=>r.name,r=>r.id,'请选择档位');customSelect('custom-count',result.limits.player_counts,r=>r+' 人',r=>r);customSelect('custom-template',result.templates,r=>r.name,r=>r.id,'不引用模板');customPresentation();$('custom-options-state').textContent='配置已读取；刷新不会覆盖本单内容';
 }catch(e){if(gen===customOptionsGeneration&&!stopped)$('custom-options-state').textContent='配置读取失败：'+e.message;throw e;}
}
function customTemplateChanged(specOnly=false){
 const template=customOptions?.templates.find(t=>String(t.id)===$('custom-template').value);if(!template){$('custom-template-spec').replaceChildren(new root.Option('不引用规格',''));invalidateQuote();return;}
 if(!specOnly){customSelect('custom-template-spec',template.specs||[],s=>s.name,s=>s.id,'不引用规格');$('custom-template-spec').value='';$('custom-game').value=String(template.game_service_id);customGroups();$('custom-group').value=String(template.group_id);$('custom-product-type').value=template.product_type;$('custom-name').value=template.name;$('custom-count').value=String(template.required_players);}
 const source=specOnly?(template.specs||[]).find(s=>String(s.id)===$('custom-template-spec').value)||template:template;
 $('custom-price').value=source.unit_price_yuan;$('custom-commission').value=source.commission_rate;$('boss-note').value=source.service_content;customPresentation();invalidateQuote();
}
const customAction='dispatch.create_custom',customStorageKey=()=> 'staff-custom-dispatch-'+d.body.dataset.actor;
let customPending=null,customBusy=false;
const customBlocked=()=>customBusy||!!customPending;
function sharedDispatchBlocked(){return customBlocked()||dispatchSending||!!dispatchCtl?.current();}
function customIntent(p){
 const b=p?.payload,q=p?.preview,body=q?.normalized_input,keys=['customer_ref','game_service_id','group_id','product_type','service_name','service_content','fulfillment_mode','required_players','required_player_types','target_player_ids','requires_escort_qualification','billing_unit','hours','unit_price_yuan','commission_rate','game_id','template_package_id','template_spec_id'];
 if(!p||p.corrupt||p.schema_version!=='staff-custom-v1'||p.action!==customAction||p.actor_id!==String(actor?.id)||!validUUID(p.request_key)||p.request_key!==p.request_key.toLowerCase()||p.operation_id!==p.request_key||b?.operation_id!==p.request_key||b.request_key!==p.request_key||b.quote_version!==q?.quote_version||b.received!==true||typeof b.receipt_note!=='string'||!b.receipt_note.trim()||[...b.receipt_note].length>200||!body||customCanonical(Object.keys(body).sort())!==customCanonical(keys.sort())||customCanonical(Object.keys(b).sort())!==customCanonical([...keys,'operation_id','request_key','quote_version','received','receipt_note'].sort())||keys.some(k=>customCanonical(b[k])!==customCanonical(body[k])))throw new Error('原自定义派单身份、动作或完整请求损坏；不换号、不自动重发');
 if(typeof body.customer_ref!=='string'||!body.customer_ref||!['game_service_id','group_id'].every(k=>Number.isSafeInteger(body[k])&&body[k]>0)||!['normal','fun','special','guarantee'].includes(body.product_type)||body.billing_unit!==(body.product_type==='guarantee'?'order':'hour')||(body.billing_unit==='order'?body.hours!==null:!Number.isInteger(body.hours)||body.hours<1||body.hours>24)||typeof body.service_name!=='string'||!body.service_name.trim()||[...body.service_name].length>80||typeof body.service_content!=='string'||!body.service_content.trim()||[...body.service_content].length>300||typeof body.game_id!=='string'||[...body.game_id].length>100||typeof body.requires_escort_qualification!=='boolean'||!['public','targeted'].includes(body.fulfillment_mode)||![1,2,3].includes(body.required_players)||!Array.isArray(body.target_player_ids)||!Array.isArray(body.required_player_types)||!['template_package_id','template_spec_id'].every(k=>body[k]===null||Number.isSafeInteger(body[k])&&body[k]>0)||body.template_spec_id!==null&&body.template_package_id===null||customDecimal(body.unit_price_yuan)!==body.unit_price_yuan||customDecimal(body.commission_rate,true)!==body.commission_rate)throw new Error('原自定义派单内容或金额不完整');
 if(body.fulfillment_mode==='targeted'){
  if(body.required_player_types.length||body.target_player_ids.length!==body.required_players||new Set(body.target_player_ids).size!==body.required_players||body.target_player_ids.some(id=>!Number.isSafeInteger(id)||id<1))throw new Error('原指定名单不完整');
 }else {let count=0;const types=new Set();for(const t of body.required_player_types){if(!t||!Number.isSafeInteger(t.type_id)||t.type_id<1||types.has(t.type_id)||!Number.isInteger(t.count)||t.count<1)throw new Error('原公开名额不完整');types.add(t.type_id);count+=t.count;}if(count!==body.required_players||body.target_player_ids.length)throw new Error('原公开人数不一致');}
 validateCustomQuote(q,body,p.actor_id);return 'custom/submissions/'+encodeURIComponent(p.request_key)+'/';
}
function restoreCustomIntent(){
 try{const raw=root.sessionStorage.getItem(customStorageKey());if(raw===null)return;const p=JSON.parse(raw);customIntent(p);customPending=p;}
 catch(_){customPending={corrupt:true};notice('本地自定义派单记录损坏、身份或动作不符；已停止新写入，请人工核查原记录，不会删除或换键。',true);}
}
function guardCustomStorage(p){
 if(customPending!==p||root.sessionStorage.getItem(customStorageKey())!==JSON.stringify(p)){customPending={corrupt:true};dispatchControls();throw new Error('本地原自定义意图已变化；保留记录，停止旧请求，请人工核查');}customIntent(p);
}
function customReceipt(r,p){
 if(r?.schema_version!=='staff-custom-v1'||r.request_key!==p.request_key||r.operation_id!==p.operation_id||String(r.actor_id)!==p.actor_id||r.action!==customAction||r.status!=='succeeded'||typeof r.order_no!=='string'||!r.order_no.trim()||typeof r.order_status!=='string'||!r.order_status||r.quote_version!==p.payload.quote_version||customCanonical(r.request_payload)!==customCanonical(p.payload)||r.total_amount_yuan!==p.preview.total_amount_yuan||r.service_name!==p.payload.service_name||r.source!=='staff'||r.payment_method!=='staff_offline'||r.paid!==true)throw new Error('原回执身份、完整请求、报价、金额或线下收款状态不匹配；结果仍待核实');
 return r;
}
function customControls(){
 $('diamond-upload').disabled=stopped||sharedDispatchBlocked()||writing||!!pending||evidenceUploading;
 if(stopped||sharedDispatchBlocked()){d.querySelectorAll('[data-operation-form] fieldset').forEach(n=>n.disabled=true);d.querySelectorAll('[data-renewal-adjust],#fine-submit').forEach(n=>n.disabled=true);}
 const box=$('custom-pending');if(!box)return;box.hidden=!customPending;$('custom-pending-label').textContent=customPending?.corrupt?'记录损坏、身份或动作不符，请人工核查。':customPending?'操作号 '+customPending.request_key+' · '+customPending.payload.service_name+' · 原报价 ¥'+customPending.preview.total_amount_yuan:'';
 ['custom-check-submission','custom-retry-submission'].forEach(id=>$(id).disabled=stopped||customBusy||writing||!!customPending?.corrupt);
}
async function verifyCustomSubmission(p,postResult,view){
 guardCustomStorage(p);if(postResult)customReceipt(postResult,p);
 const result=await dispatchAPI(customIntent(p));guardCustomStorage(p);const receipt=customReceipt(result,p);
 if(postResult&&postResult.order_no!==receipt.order_no)throw new Error('原创建与查询订单号不一致');
 root.sessionStorage.removeItem(customStorageKey());customPending=null;invalidateQuote();$('receipt-note').value='';
 const success='自定义派单已核实：'+receipt.order_no+' · 线下实收 ¥'+receipt.total_amount_yuan+' · '+receipt.order_status+'，等待陪玩本人接单 / 接受；发布不发工资。';notice(success,false,view);
 try{await loadDispatchOrders(dispatchOrdersPage);}catch(e){if(!stopped)notice(success+' 列表刷新失败，请重新查询；订单已保存，请勿重复派单。'+e.message,true,view);}
}
async function sendCustomIntent(p,retry=false,view=adjustmentView()){
 guardCustomStorage(p);let post;
 try{post=await dispatchAPI('custom/orders/',p.payload);}catch(e){if(stopped)throw e;await verifyCustomSubmission(p,null,view);return;}
 await verifyCustomSubmission(p,post,view);
}
async function publishCustom(){
 if(customBlocked()||writing||pending||dispatchSending||dispatchCtl?.current())throw new Error('原操作正在处理或待核实，请查询原键');
 const body=customPayload(),q=quoted,gen=quoteGeneration,generation=epoch,receipt_note=customText('receipt-note','收款说明',200),view=adjustmentView();
 if(!q||quoteBody!==JSON.stringify(body)||!$('received').checked)throw new Error('请重新核价并核实收到本单金额');validateCustomQuote(q,body,actor.id);
 if(!root.confirm('为「'+selectedCustomer.nickname+'」创建自定义'+(body.fulfillment_mode==='targeted'?'指定邀请':'公开单')+'，已线下收款 ¥'+q.total_amount_yuan+'？不会扣钻，不代接或代开打。'))return;
 customBusy=true;pendingControls();dispatchControls();
 try{await identity('dispatch.use_console');if(stopped||generation!==epoch||gen!==quoteGeneration||quoted!==q||customCanonical(customPayload())!==customCanonical(body))throw new Error('内容或报价已变化，尚未提交');
 if(root.sessionStorage.getItem(customStorageKey())!==null){restoreCustomIntent();throw new Error('发现原自定义意图，请先查询，不能创建新键');}
 const key=root.crypto.randomUUID(),p={schema_version:'staff-custom-v1',action:customAction,actor_id:String(actor.id),request_key:key,operation_id:key,preview:JSON.parse(JSON.stringify(q)),payload:{...body,quote_version:q.quote_version,received:true,receipt_note,request_key:key,operation_id:key}};customIntent(p);root.sessionStorage.setItem(customStorageKey(),JSON.stringify(p));customPending=p;dispatchControls();await sendCustomIntent(p,false,view);
 }catch(e){notice((customPending?'自定义派单结果待核实，已保留原账号、原键和完整请求；先查询原键，不自动重发。':'自定义派单尚未提交：')+e.message,true,view);}
 finally{customBusy=false;pendingControls();dispatchControls();}
}
async function recoverCustom(retry=false){
 if(customBusy||writing||dispatchSending)throw new Error('原请求正在处理，请稍后查询');const p=customPending;customIntent(p);guardCustomStorage(p);customBusy=true;pendingControls();dispatchControls();const view=adjustmentView();
 try{await identity('dispatch.use_console');guardCustomStorage(p);
 if(retry){if(!root.confirm('仅重发原自定义请求：'+p.payload.service_name+'，原报价 ¥'+p.preview.total_amount_yuan+'；操作号 '+p.request_key+'。完整原内容和原键不变，确认？'))return;await sendCustomIntent(p,true,view);}else await verifyCustomSubmission(p,null,view);
 }catch(e){notice('自定义派单结果待核实，保留原键、完整请求和写锁；404 / 409 不代表可换键。'+e.message,true,view);}
 finally{customBusy=false;pendingControls();dispatchControls();}
}
let customPlayerGeneration=0,customPlayerTimer=null;
function discardCustomPlayers(){
 customPlayerGeneration++;root.clearTimeout(customPlayerTimer);const input=$('custom-player-query'),box=$('custom-player-results');if(!input)return;box.replaceChildren();box.hidden=true;box.setAttribute('aria-busy','false');input.setAttribute('aria-expanded','false');input.removeAttribute('aria-activedescendant');$('custom-player-pager').hidden=true;
}
function renderCustomPlayers(){
 const box=$('custom-selected-players');box.replaceChildren();customSelectedPlayers.forEach(p=>{const item=text('li',p.name+' · '+p.type_name+' · #'+p.id+' '),remove=text('button','移除');remove.type='button';remove.setAttribute('aria-label','移除'+p.name);remove.onclick=()=>{if(!pickerEditable())return;customSelectedPlayers=customSelectedPlayers.filter(r=>r.id!==p.id);discardCustomPlayers();renderCustomPlayers();invalidateQuote();};item.append(remove);box.append(item);});$('custom-target-count').textContent='已选'+customSelectedPlayers.length+'人（人数随名单确定）';
}
async function searchCustomPlayers(page=1){
 const input=$('custom-player-query');if(!pickerEditable()||!customMode()||!targetedMode()||input.dataset.composing==='true')return;
 discardCustomPlayers();const q=input.value,gen=++customPlayerGeneration,generation=epoch,actorId=String(actor.id),panel=panelGeneration,box=$('custom-player-results');
 if(!q.trim()){$('custom-player-state').textContent='输入陪玩姓名后搜索';return;}box.setAttribute('aria-busy','true');$('custom-player-state').textContent='搜索中…';
 const current=()=>!stopped&&generation===epoch&&actorId===String(actor?.id)&&panel===panelGeneration&&gen===customPlayerGeneration&&q===input.value&&pickerEditable()&&customMode()&&targetedMode();
 try{const result=await dispatchAPI('custom/players/?q='+encodeURIComponent(q)+'&page='+page);if(!current())return;
 if(!result||!Array.isArray(result.results)||!Number.isSafeInteger(result.page)||!Number.isSafeInteger(result.pages)||result.page<1||result.pages<result.page||!Number.isSafeInteger(result.count)||result.count<0)throw new Error('陪玩分页格式不完整');
 const seen=new Set();for(const p of result.results){if(!p||!Number.isSafeInteger(p.id)||p.id<1||seen.has(p.id)||typeof p.name!=='string'||typeof p.type_name!=='string'||typeof p.available!=='boolean'||typeof p.unavailable_reason!=='string')throw new Error('陪玩账号数据不完整');seen.add(p.id);}
 box.hidden=!result.results.length;input.setAttribute('aria-expanded',String(!box.hidden));result.results.forEach((p,i)=>{const selected=customSelectedPlayers.some(r=>r.id===p.id),b=pickerOption('custom-player-query',gen,i,p.name+' · '+p.type_name+' · #'+p.id+(selected?' · 已选':p.available?'':' · '+p.unavailable_reason));b.disabled=selected||!p.available||customSelectedPlayers.length>=3;
 b.onclick=()=>{if(!current()||b.disabled||box.hidden)return;customSelectedPlayers.push({id:p.id,name:p.name,type_name:p.type_name});discardCustomPlayers();renderCustomPlayers();invalidateQuote();$('custom-player-state').textContent='已加入 '+p.name+'；可继续搜索或移除';};box.append(b);});
 $('custom-player-state').textContent=result.results.length?'选择账号加入名单；接单资格由服务端重验':'没有符合条件的陪玩';$('custom-player-pager').hidden=result.pages<=1;pager('custom-player-pager',result,p=>{if(current())return searchCustomPlayers(p);});
 }catch(e){if(current())$('custom-player-state').textContent='搜索失败：'+e.message;}
 finally{if(gen===customPlayerGeneration)box.setAttribute('aria-busy','false');}
}
function installCustomPlayerPicker(){
 const input=$('custom-player-query'),box=$('custom-player-results');input.setAttribute('role','combobox');input.setAttribute('aria-autocomplete','list');input.setAttribute('aria-controls',box.id);input.setAttribute('aria-expanded','false');box.setAttribute('role','listbox');box.setAttribute('aria-label','真实陪玩账号');
 input.oninput=e=>{if(!pickerEditable())return;discardCustomPlayers();if(e?.isComposing||input.dataset.composing==='true')return;customPlayerTimer=root.setTimeout(()=>run(()=>searchCustomPlayers())(),180);};
 input.addEventListener('compositionstart',()=>{input.dataset.composing='true';discardCustomPlayers();});input.addEventListener('compositionend',()=>{input.dataset.composing='false';input.oninput();});
 input.onkeydown=e=>{if(!pickerEditable()||e.isComposing||e.keyCode===229||input.dataset.composing==='true')return;const items=box.hidden?[]:[...box.querySelectorAll('button[role="option"]')].filter(b=>!b.disabled),active=items.findIndex(b=>b.id===input.getAttribute('aria-activedescendant'));
 if(e.key==='Escape'){e.preventDefault();discardCustomPlayers();return;}if(['ArrowDown','ArrowUp'].includes(e.key)&&items.length){e.preventDefault();const i=(active+(e.key==='ArrowDown'?1:active<0?0:-1)+items.length)%items.length;items.forEach((b,n)=>b.setAttribute('aria-selected',String(n===i)));input.setAttribute('aria-activedescendant',items[i].id);items[i].scrollIntoView?.({block:'nearest'});}if(e.key==='Enter'){e.preventDefault();if(active>=0)items[active].click();else run(()=>searchCustomPlayers())();}};
 $('custom-player-search').onclick=run(()=>searchCustomPlayers());renderCustomPlayers();
}
function installCustom(){
 restoreCustomIntent();installCustomPlayerPicker();
 const legacyPublish=$('publish').onclick;$('publish').onclick=run(e=>customMode()?publishCustom():legacyPublish(e));
 $('custom-check-submission').onclick=run(()=>recoverCustom());$('custom-retry-submission').onclick=run(()=>recoverCustom(true));
 const modeChange=$('dispatch-mode').onchange,legacyQuote=$('quote').onclick;
 $('quote').onclick=run(e=>customMode()?quoteCustom():legacyQuote(e));
 $('dispatch-content-mode').onchange=run(async()=>{if(!pickerEditable())return;discardPickerRequests();invalidateQuote();customPresentation();if(customMode()&&!customOptions)await loadCustomOptions();if(!customMode())$('dispatch-mode').onchange();});
 $('dispatch-mode').onchange=e=>{if(!pickerEditable())return;if(customMode()){discardPickerRequests();invalidateQuote();customPresentation();}else {modeChange(e);customPresentation();}};
 $('custom-options-refresh').onclick=run(async()=>{if(pickerEditable()){invalidateQuote();await loadCustomOptions();}});
 $('custom-game').onchange=()=>{customGroups();invalidateQuote();};$('custom-product-type').onchange=()=>{customPresentation();invalidateQuote();};
 $('custom-template').onchange=()=>customTemplateChanged();$('custom-template-spec').onchange=()=>customTemplateChanged(true);
 ['custom-name','custom-group','custom-count','custom-player-type','custom-price','custom-commission','custom-escort'].forEach(id=>{['input','change'].forEach(event=>$(id).addEventListener(event,()=>{if(customMode())invalidateQuote();}));});
 customPresentation();
}

const removalPermission='staff_console.remove_players';
let removalSelected=new Map(),removalQuote=null,removalSearchGeneration=0;
function invalidateRemoval(){removalQuote=null;$('removal-confirm').checked=false;$('removal-submit').disabled=true;$('removal-preview-result').textContent='';}
function removalPayload(){
 const rows=[...removalSelected.values()];
 if(!rows.length||rows.length>30)throw new Error('请选择1至30个准确账号');
 const action=$('removal-action').value,refs={};
 if(action==='restore')for(const row of rows){if(!row.effective_player.removed||!validUUID(row.effective_player.removal_operation_id))throw new Error('解除仅适用于当前已移除账号，请重新查人');refs[String(row.profile_id)]=row.effective_player.removal_operation_id;}
 return {profile_ids:rows.map(p=>p.profile_id).sort((a,b)=>a-b),action,reason:required('removal-reason','原因'),restore_operations:refs};
}
function drawRemovalSelected(){
 const box=$('removal-selected');box.replaceChildren();
 for(const row of removalSelected.values()){
  const label=text('p',row.nickname+' · 客户资料 #'+row.profile_id+' / 用户 #'+row.user_id+' / 陪玩 '+(row.player_id??'无档案')+' · '+row.effective_player.state);
  const remove=text('button','取消选择');remove.type='button';remove.onclick=()=>{removalSelected.delete(row.profile_id);invalidateRemoval();drawRemovalSelected();};label.append(remove);box.append(label);
 }
}
function removalResult(operation){
 allow(removalPermission);
 if(operation.status!=='succeeded'||!operation.action?.startsWith('players.')||!Array.isArray(operation.result?.results)||typeof operation.result.all_applied!=='boolean')throw new Error('处置回执不完整，保留原操作号查询');
 const box=$('removal-receipt');box.replaceChildren(text('h2',operation.result.all_applied?'本批逐人全部已应用':'本批非全部成功，请核对逐人结果'),text('p','操作号 '+operation.operation_id),text('pre',jsonText(operation.result.results)),text('p','未自动上线、恢复商品、清账、退款或解除账号封禁。'));
 removalSelected.clear();drawRemovalSelected();invalidateRemoval();
}
function installPlayerRemovals(){
 if(!$('removal-form'))return;
 $('removal-search').onsubmit=run(async()=>{
  allow(removalPermission);const query=required('removal-query','查询条件'),mine=++removalSearchGeneration;
  const data=await api('player-removals/search/?q='+encodeURIComponent(query));if(mine!==removalSearchGeneration||query!==$('removal-query').value.trim())return;
  const box=$('removal-results');box.replaceChildren();
  for(const row of data.results){const card=text('article','');card.append(text('h3',row.nickname+' · 客户资料 #'+row.profile_id+' / 用户 #'+row.user_id),text('p','陪玩 '+(row.player_id??'无档案')+' · 当前资格 '+row.effective_player.state+' · 账号 '+row.account_status));const choose=text('button','选择此账号');choose.type='button';choose.onclick=run(()=>{if(removalSelected.size>=30&&!removalSelected.has(row.profile_id))throw new Error('最多30人');removalSelected.set(row.profile_id,row);invalidateRemoval();drawRemovalSelected();});card.append(choose);box.append(card);}
  if(!data.results.length)box.append(text('p','未找到。请核对客户资料ID / 用户ID或精确昵称；不会自动新建档案。'));
 });
 $('removal-query').oninput=()=>{removalSearchGeneration++;};
 $('removal-action').onchange=invalidateRemoval;$('removal-reason').oninput=invalidateRemoval;
 $('removal-confirm').onchange=()=>{$('removal-submit').disabled=!removalQuote||!$('removal-confirm').checked;};
 $('removal-preview').onclick=run(async()=>{allow(removalPermission);const payload=removalPayload(),key=JSON.stringify(payload);invalidateRemoval();const data=await api('player-removals/preview/',payload,false,removalPermission);if(JSON.stringify(removalPayload())!==key)throw new Error('选择或原因已变化，请重新预览');removalQuote=key;$('removal-preview-result').textContent=jsonText(data);});
 $('removal-form').onsubmit=run(async()=>{const payload=removalPayload();if(!removalQuote||removalQuote!==JSON.stringify(payload)||!$('removal-confirm').checked)throw new Error('请重新预览并勾选确认');if(!root.confirm('确认仅'+(payload.action==='remove'?'移除':'解除本次移除')+'所选 '+payload.profile_ids.length+' 个陪玩资格？不影响普通客户和旧账。'))return;await operate('players.'+payload.action,'player-removals/action/',payload,removalPermission);notice('已读取处置回执；请核对本批逐人结果。');});
}

function installAudit(){$('audit-refresh').onclick=run(()=>loadAudit());}
root.StaffConsole={api,notice,text,decimal,operate,recover,submissionController};
d.addEventListener('DOMContentLoaded',boot);
})(typeof window==='undefined'?globalThis:window);
