'use strict';
// Ephemeral, account/session-bound control leases. No camera data or login secrets stored.
const crypto=require('crypto');
const {checkWriteOrigin}=require('./srtp_origin');
const DEVICE_TTL=20000, CONTROL_TTL=40000, COMMAND_TTL=5000;
const TERMINAL=new Set(['saved','applied','failed','cancelled','expired','rejected']);
const LABELS=new Set(['READING','TARGET',null]);
function register(router,options={}) {
  const web=options.web;
  const now=options.now||Date.now;
  const slots=new Map();
  const waitMs=options.waitMs??8000;
  const random=()=>crypto.randomBytes(24).toString('hex');
  const fail=(code,text)=>{throw web.httpError(code,text);};
  function user(req) {
    const u=web.requireUser(req);
    if(!['staff','admin'].includes(u.user_permission))fail(403,'需要SRTP专属权限');
    checkWriteOrigin(req,web.httpError);
    return u;
  }
  function stateFor(u) {
    // Prune inactive accounts; state is deliberately not persisted across server restarts.
    for(const [id,s] of slots)if(now()-s.touched>3600000)slots.delete(id);
    if(!slots.has(u.id))slots.set(u.id,{commands:new Map(),device:null,control:null,waiters:{},touched:now()});
    const s=slots.get(u.id);s.touched=now();
    expire(s);
    while(s.commands.size>100)s.commands.delete(s.commands.keys().next().value);
    return s;
  }
  const online=(lease,ttl)=>lease&&now()-lease.seen<ttl;
  function expire(s) {
    for(const c of s.commands.values()){
      if(['queued','delivered'].includes(c.state)&&now()>=c.expires)c.state='expired';
      if(c.action==='annotate'&&c.state==='accepted'&&now()>=c.expires+waitMs){
        c.state='failed';
        c.message='未收到电脑回执，请核对当前标注';
      }
    }
  }
  function invalidate(s) {for(const c of s.commands.values())if(['queued','delivered'].includes(c.state))c.state='expired';}
  function lease(req,s,kind) {
    const value=s[kind];
    if(!online(value,kind==='device'?DEVICE_TTL:CONTROL_TTL)||value.token!==req.headers['x-srtp-lease']||value.sid!==web.currentSessionDbId(req))fail(410,'遥控会话已失效或被接管，请重新连接');
    value.seen=now();return value;
  }
  const text=(value,max=200)=>typeof value==='string'?value.slice(0,max):'';
  function cleanState(x={}) {
    if(!x||typeof x!=='object'||Array.isArray(x))fail(400,'应用状态格式不正确');
    const result={};
    for(const k of ['ready','camera_active','collecting','saving','evaluation','busy'])result[k]=!!x[k];
    for(const k of ['person','glasses','setup','context','phase','message'])result[k]=text(x[k],k==='message'?400:200);
    result.evaluation_id=result.evaluation&&/^[a-f0-9]{32}$/.test(x.evaluation_id||'')?x.evaluation_id:null;
    result.label=result.evaluation_id&&LABELS.has(x.label)?x.label:null;
    result.remaining=typeof x.remaining==='number'&&Number.isFinite(x.remaining)?Math.max(0,Math.min(120,x.remaining)):0;
    if(x.result&&typeof x.result==='object')result.result={id:text(x.result.id),state:text(x.result.state),
      batch_id:text(x.result.batch_id),frames:Math.max(0,Number(x.result.frames)||0),
      valid_frames:Math.max(0,Number(x.result.valid_frames)||0),message:text(x.result.message,400)};
    return result;
  }
  function view(s) {
    return {online:!!online(s.device,DEVICE_TTL),device_name:s.device?.name||'',
      state:online(s.device,DEVICE_TTL)?s.device.state:null,
      commands:[...s.commands.values()].slice(-15).map(c=>({id:c.id,action:c.action,state:c.state,message:c.message||'',result:c.result||null,
        ...(c.action==='annotate'?{label:c.label,apply_ms:c.apply_ms??null}:{})}))};
  }
  function controllerView(s) {
    const value=view(s);
    return {...value,cursor:crypto.createHash('sha256').update(JSON.stringify(value)).digest('hex')};
  }
  function wake(s) {
    for(const waiter of Object.values(s.waiters))waiter.wake();
  }
  function waitFor(req,res,s,kind,read) {
    const token=lease(req,s,kind).token;
    const value=read();
    if(value!==null)return value;
    const previous=s.waiters[kind];
    if(previous&&previous.token===token)fail(409,'已有等待请求，请稍后重试');
    if(previous)previous.wake();
    return new Promise((resolve,reject)=>{
      const cleanup=()=>{
        clearTimeout(timer);
        res.off('close',onClose);
        if(s.waiters[kind]===waiter)delete s.waiters[kind];
      };
      const onClose=()=>{cleanup();resolve(null);};
      const finish=(timeout=false)=>{
        try {
          if(s[kind]?.token!==token)fail(410,'遥控会话已失效或被接管，请重新连接');
          user(req);
          expire(s);
          const value=read();
          if(value===null&&!timeout)return;
          lease(req,s,kind);
          cleanup();
          resolve(value??(kind==='device'?{commands:[]}:controllerView(s)));
        } catch(error){cleanup();reject(error);}
      };
      const waiter={token,wake:()=>finish()};
      const timer=setTimeout(()=>finish(true),waitMs);
      s.waiters[kind]=waiter;
      res.once('close',onClose);
    });
  }
  function post(path,fn) {router.post('/api/srtp/remote'+path,async(req,res)=>{
    user(req);
    if(!String(req.headers['content-type']||'').toLowerCase().startsWith('application/json'))fail(415,'需要JSON请求');
    const body=web.requirePlainObject(await web.readJsonBody(req));
    const u=user(req),s=stateFor(u); // Recheck after async body parsing.
    try {
      const result=await fn(req,body,s,res);
      if(!res.destroyed&&result!==null)return web.sendJson(res,200,{ok:true,...result});
    } finally {wake(s);}
  });}
  post('/device/open',(req,b,s)=>{
    if(online(s.device,DEVICE_TTL)) {
      if(b.resume===s.device.token&&s.device.sid===web.currentSessionDbId(req)){s.device.seen=now();return {lease:s.device.token};}
      if(b.takeover!==true)fail(409,'此账号已有应用端遥控会话，请确认接管');
    }
    invalidate(s);
    s.device={token:random(),sid:web.currentSessionDbId(req),seen:now(),name:text(b.name,80)||'电脑程序',state:cleanState(),protocol:b.protocol===2?2:1};
    return {lease:s.device.token,protocol:2};
  });
  function updateDevice(d,b,s) {
    d.state=cleanState(b.state);
    if(d.protocol!==2)d.state.evaluation_id=null;
    for(const ack of Array.isArray(b.acks)?b.acks.slice(0,20):[]) {
      const c=s.commands.get(ack.id);
      if(!c||c.device!==d.token||TERMINAL.has(c.state))continue;
      if(c.state!=='accepted'||!(c.action==='annotate'?['applied','rejected']:['accepted','saved','failed','cancelled','rejected']).includes(ack.state))continue;
      c.state=ack.state;c.message=text(ack.message,400);c.result=ack.result?cleanState({result:ack.result}).result:null;
      if(ack.state==='applied'&&Number.isFinite(ack.apply_ms))c.apply_ms=Math.max(0,Math.min(5000,ack.apply_ms));
    }
  }
  function commandsFor(s,d) {
    const commands=[];
    for(const c of s.commands.values())if(['queued','delivered'].includes(c.state)&&c.device===d.token) {
      if(!online(s.control,CONTROL_TTL)||c.control!==s.control.token){c.state='expired';continue;}
      if(now()>=c.expires){c.state='expired';continue;}
      c.state='delivered';commands.push({id:c.id,action:c.action,context:c.context,notes:c.notes,prepare:c.prepare,duration:c.duration,valid_for_ms:c.expires-now(),
        ...(c.action==='annotate'?{label:c.label,evaluation_id:c.evaluation_id}:{})});
    }
    return {commands};
  }
  post('/device/poll',(req,b,s)=>{
    const d=lease(req,s,'device');updateDevice(d,b,s);
    return commandsFor(s,d);
  });
  post('/device/state',(req,b,s)=>{
    const d=lease(req,s,'device');updateDevice(d,b,s);
    return {};
  });
  post('/device/wait',(req,b,s,res)=>waitFor(req,res,s,'device',()=>{
    const result=commandsFor(s,s.device);
    return result.commands.length?result:null;
  }));
  post('/device/authorize',(req,b,s)=>{
    const d=lease(req,s,'device'),c=s.commands.get(b.id);
    if(!c||c.device!==d.token||!['queued','delivered'].includes(c.state)||now()>=c.expires||!online(s.control,CONTROL_TTL)||c.control!==s.control.token)fail(409,'指令已失效，不会执行');
    if(c.context!==d.state.context) {c.state='rejected';fail(409,'采集条件已变化，请刷新状态');}
    if(c.action==='annotate'&&c.evaluation_id!==d.state.evaluation_id){c.state='rejected';fail(409,'评估已结束或已切换');}
    c.state='accepted';return {valid_for_ms:c.expires-now()};
  });
  post('/device/close',(req,b,s)=>{lease(req,s,'device');invalidate(s);s.device=null;return {};});
  post('/controller/open',(req,b,s)=>{
    if(!online(s.device,DEVICE_TTL))fail(412,'电脑未连接，请在应用端登录并开启网页遥控');
    if(online(s.control,CONTROL_TTL)) {
      if(b.resume===s.control.token&&s.control.sid===web.currentSessionDbId(req)){
        invalidate(s);s.control.token=random();s.control.seen=now();return {lease:s.control.token,...controllerView(s)};
      }
      if(b.takeover!==true)fail(409,'已有网页控制会话，是否接管？');
    }
    invalidate(s);s.control={token:random(),sid:web.currentSessionDbId(req),seen:now()};
    return {lease:s.control.token,...controllerView(s)};
  });
  post('/controller/poll',(req,b,s)=>{lease(req,s,'control');return view(s);});
  post('/controller/wait',(req,b,s,res)=>waitFor(req,res,s,'control',()=>{
    const value=controllerView(s);
    return value.cursor!==b.cursor?value:null;
  }));
  post('/controller/close',(req,b,s)=>{lease(req,s,'control');invalidate(s);s.control=null;return {};});
  post('/commands',(req,b,s)=>{
    const control=lease(req,s,'control');
    if(!online(s.device,DEVICE_TTL))fail(412,'电脑已离线，指令未发送');
    if(typeof b.id!=='string'||!/^[a-zA-Z0-9_-]{16,80}$/.test(b.id))fail(400,'指令编号无效');
    if(!['reading','target','cancel','annotate'].includes(b.action))fail(400,'不支持此操作');
    const annotation=b.action==='annotate';
    if(annotation&&!LABELS.has(b.label))fail(400,'标注值无效');
    const old=s.commands.get(b.id);
    const prepare=b.prepare??3, duration=b.duration??3;
    if(old) {
      if(old.control!==control.token||old.action!==b.action||old.context!==b.context||old.notes!==text(b.notes,300)||old.prepare!==prepare||old.duration!==duration
        ||(annotation&&(old.label!==b.label||old.evaluation_id!==b.evaluation_id)))fail(409,'同一指令编号内容冲突');
      return {id:old.id,state:old.state};
    }
    const d=s.device;
    if(!b.context||b.context!==d.state.context)fail(409,'采集条件已变化，请等待刷新');
    const active=[...s.commands.values()].some(c=>c.device===d.token&&!TERMINAL.has(c.state));
    if(annotation){
      if(!b.evaluation_id||b.evaluation_id!==d.state.evaluation_id)fail(409,'请先在新版电脑程序开始本轮评估');
      if(active)fail(409,'上一条指令尚未完成');
    } else if(b.action!=='cancel'&&(!d.state.ready||d.state.evaluation||active))fail(409,'电脑尚未就绪或正在采集/保存/评估');
    if(b.action==='cancel'&&(!d.state.collecting||d.state.saving))fail(409,'当前没有可取消的采集，保存阶段不可取消');
    if(!Number.isInteger(prepare)||prepare<1||prepare>10)fail(400,'准备时间需为1至10秒');
    if(!Number.isInteger(duration)||duration<1||duration>60)fail(400,'采集持续时间需为1至60秒');
    s.commands.set(b.id,{id:b.id,action:b.action,device:d.token,control:control.token,context:b.context,
      notes:text(b.notes,300),prepare,duration,state:'queued',expires:now()+COMMAND_TTL,
      ...(annotation?{label:b.label,evaluation_id:b.evaluation_id}:{})});
    return {id:b.id,state:'queued'};
  });
  return {slots}; // Injectable for isolated tests; not exposed over HTTP.
}
module.exports={register};
