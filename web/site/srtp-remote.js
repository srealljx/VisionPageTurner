'use strict';
const el=id=>document.getElementById(id),remote=srtpRemote;
let lease=null,timer=null,sending=false,view=null,pending=null;
let waiting=null,connected=false,retryDelay=1000,receipt=null;
let screenLock=null,requestingLock=false;
const preferencesKey='srtp.remote.capture-timing.v1';
const validPrepare=value=>[1,3,5,10].includes(value);
const validDuration=value=>Number.isInteger(value)&&value>=1&&value<=60;

function restoreTiming() {
  try {
    const saved=JSON.parse(localStorage.getItem(preferencesKey));
    if(validPrepare(saved?.prepare))el('prepare').value=String(saved.prepare);
    if(validDuration(saved?.duration))el('duration').value=String(saved.duration);
  } catch { /* Storage may be disabled. */ }
}

function rememberTiming() {
  const prepare=Number(el('prepare').value);
  const raw=el('duration').value.trim();
  const duration=raw===''?3:Number(raw);
  if(!validPrepare(prepare)||!validDuration(duration))return;
  try {localStorage.setItem(preferencesKey,JSON.stringify({prepare,duration}));} catch {}
}

function wantsScreenLock() {
  return !!lease&&connected&&el('keep-awake').checked&&document.visibilityState==='visible';
}

async function updateScreenLock() {
  if(typeof navigator==='undefined'||!navigator.wakeLock)return;
  if(!wantsScreenLock()){
    el('wake-status').textContent='';
    const lock=screenLock;
    screenLock=null;
    if(lock&&!lock.released)await lock.release().catch(()=>{});
    return;
  }
  if(requestingLock||screenLock&&!screenLock.released)return;
  requestingLock=true;
  try {
    const lock=await navigator.wakeLock.request('screen');
    if(!wantsScreenLock()){await lock.release();return;}
    screenLock=lock;
    el('wake-status').textContent='已开启';
    lock.addEventListener('release',()=>{
      if(screenLock===lock){screenLock=null;el('wake-status').textContent='';}
    });
  } catch {
    el('wake-status').textContent='';
  } finally {
    requestingLock=false;
  }
}
const terminal=new Set(['saved','applied','failed','cancelled','expired','rejected']);
const marks={'mark-reading':'READING','mark-target':'TARGET','mark-none':null};
const labelText=label=>({READING:'实际在读谱',TARGET:'实际在看翻页区'}[label]||'暂不标注');
function disable() {for(const id of ['reading','target','cancel',...Object.keys(marks)])el(id).disabled=true;}
function render(value) {
  view=value;const state=value.state||{};
  el('connection').textContent=value.online?'已连接 · 此网页持有控制权':'电脑已离线或遥控已关闭';
  el('connection').className='bar '+(value.online?'on':'off');
  el('device').textContent=[value.device_name||'电脑',state.person||'',state.glasses==='yes'?'戴眼镜':state.glasses==='no'?'不戴眼镜':'未选择眼镜条件',state.setup||''].filter(Boolean).join(' · ');
  const phase={preparing:'准备中',collecting:'正在采集',saving:'正在保存',saved:'保存完成',failed:'采集/保存失败',cancelled:'采集已取消'};
  el('progress').textContent=value.online?(phase[state.phase]||state.message||'等待操作')+((state.collecting)?' · 本轮剩余 '+Number(state.remaining||0).toFixed(1)+' 秒':''):'请在电脑重新开启网页遥控';
  const confirmed=receipt&&(value.commands||[]).find(c=>c.id===receipt.id);
  if(confirmed)receipt.observed=true;
  else if(receipt?.observed)receipt=null;
  const outstanding=(value.commands||[]).some(c=>!terminal.has(c.state))||!!(receipt&&!confirmed);
  el('reading').disabled=el('target').disabled=!value.online||!state.ready||outstanding||sending||!!pending;
  el('cancel').disabled=!value.online||!state.collecting||state.saving||sending||!!pending;
  el('annotation').hidden=!state.evaluation_id;
  el('evaluation-label').textContent='当前标注：'+labelText(state.label);
  for(const id of Object.keys(marks))el(id).disabled=!value.online||!state.evaluation_id||outstanding||sending||!!pending;
  const last=confirmed||(value.commands||[]).at(-1);
  if(pending||(receipt&&!confirmed))return;
  if(last) {
    const names={queued:'指令已提交，等待电脑确认',delivered:'指令正在送达电脑',accepted:'电脑已接受指令',applied:'电脑已应用标注',saved:'保存完成',failed:'执行失败',rejected:'电脑拒绝执行',cancelled:'已取消',expired:'指令已过期，请重新操作'};
    el('result').textContent=(names[last.state]||last.state)+(last.message?'：'+last.message:'');
    if(last.result?.batch_id)el('result').textContent+='\n批次：'+last.result.batch_id+'\n有效帧：'+last.result.valid_frames+'/'+last.result.frames;
    if(last.state==='applied'){
      if(confirmed&&receipt.elapsed==null)receipt.elapsed=Math.round(performance.now()-receipt.started);
      el('result').textContent+=' · '+labelText(last.label);
      if(confirmed)el('result').textContent+='\n点击至收到回执：'+receipt.elapsed+' 毫秒';
      if(last.apply_ms!=null)el('result').textContent+=' · 电脑收到至应用：'+last.apply_ms+' 毫秒';
    }
  }
}
function schedule(delay) {
  clearTimeout(timer);
  if(lease)timer=setTimeout(poll,delay);
}
async function poll() {
  if(!lease||waiting===lease)return;
  const current=lease;
  waiting=current;
  let delay=1000;
  try {
    const cursor=view?.cursor;
    const value=await remote.api(cursor?'/controller/wait':'/controller/poll',cursor?{cursor}:{},current);
    if(current!==lease)return;
    const wasConnected=connected;
    connected=true;retryDelay=1000;
    if(!wasConnected)void updateScreenLock();
    render(value);delay=value.cursor?0:1000;
  }
  catch(error) {
    if(current!==lease)return;
    if(error.status===404&&view)view={...view,cursor:null};
    connected=false;
    void updateScreenLock();
    disable();el('connection').textContent=error.message||'网络中断，正在重连';el('connection').className='bar off';
    if([401,403,410].includes(error.status)){lease=null;sessionStorage.removeItem(remote.key);}
    delay=retryDelay;retryDelay=Math.min(8000,retryDelay*2);
  } finally {
    if(waiting===current)waiting=null;
    if(current===lease)schedule(delay);
  }
}
async function connect() {
  clearTimeout(timer);disable();el('connect').disabled=true;
  try {
    let value;
    try {value=await remote.enter();}
    catch(error) {if(error.status!==409||!confirm('已有网页控制会话，是否接管？'))throw error;value=await remote.enter(true);}
    lease=value.lease;pending=null;receipt=null;connected=true;retryDelay=1000;
    el('retry').hidden=true;render(value);schedule(value.cursor?0:1000);void updateScreenLock();
  } catch(error) {
    lease=null;connected=false;void updateScreenLock();el('connection').textContent=error.status===401?'请返回账号中心登录后再进入':error.message||'连接失败';el('connection').className='bar off';
  } finally {el('connect').disabled=false;}
}
async function send(action,label) {
  if(!lease||sending)return;
  const current=lease;
  let duration=3;
  if(!pending&&action!=='cancel'&&action!=='annotate') {
    const raw=el('duration')?String(el('duration').value).trim():'3';
    duration=raw===''?3:Number(raw);
    if(!validDuration(duration)) {
      el('result').textContent='采集持续时间需为 1 至 60 的整数秒';
      return;
    }
    rememberTiming();
  }
  if(!pending){
    const context=view?.state?.context;
    pending={id:crypto.randomUUID(),action,context,...(action==='annotate'
      ?{label,evaluation_id:view?.state?.evaluation_id}
      :{prepare:Number(el('prepare').value),duration,notes:el('notes').value})};
    receipt={id:pending.id,started:performance.now()};
  }
  sending=true;disable();el('retry').hidden=true;
  try {
    const command=await remote.api('/commands',pending,current);
    if(current!==lease)return;
    pending=null;
    el('result').textContent='指令状态：'+command.state+'，等待电脑回执';
    if(!view?.cursor){clearTimeout(timer);await poll();}
  } catch(error) {
    if(current!==lease)return;
    el('result').textContent=error.message||'网络未确认，请重试原指令，不要重复新建采集';
    if(error.status){pending=null;receipt=null;}else el('retry').hidden=false;
  } finally {
    sending=false;
    if(connected&&view){
      const message=el('result').textContent;
      render(view);
      if(!receipt)el('result').textContent=message;
    }
  }
}
for(const action of ['reading','target','cancel'])el(action).onclick=()=>send(action);
for(const [id,label] of Object.entries(marks))el(id).onclick=()=>send('annotate',label);
el('retry').onclick=()=>pending&&send(pending.action);
el('connect').onclick=connect;
el('release').onclick=async()=>{
  clearTimeout(timer);disable();
  try {if(lease)await remote.api('/controller/close',{},lease);lease=null;pending=null;connected=false;void updateScreenLock();disable();sessionStorage.removeItem(remote.key);el('connection').textContent='控制权已释放，已开始的采集将继续保存';}
  catch(error){el('connection').textContent=error.message||'释放未确认，可重试';schedule(1000);}
};
restoreTiming();
el('prepare').onchange=el('duration').onchange=rememberTiming;
if(typeof navigator!=='undefined'&&navigator.wakeLock){
  el('wake-option').hidden=false;
  el('keep-awake').onchange=()=>void updateScreenLock();
  document.addEventListener('visibilitychange',()=>void updateScreenLock());
  window.addEventListener('pagehide',()=>{
    const lock=screenLock;
    screenLock=null;
    if(lock&&!lock.released)void lock.release().catch(()=>{});
  });
}
connect();
