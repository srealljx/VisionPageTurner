'use strict';
// Test identity headers exist only in this isolated loopback fixture, never in remote.js.
const http=require('http'),assert=require('node:assert/strict');
const {register}=require('./remote');
let clock=Date.now();
const routes=new Map();
const router={post:(path,fn)=>routes.set(path,fn)};
const web={httpError:(statusCode,message)=>Object.assign(new Error(message),{statusCode}),
  requireUser(req){if(!req.headers['x-test-user'])throw this.httpError(401,'未登录');return {id:Number(req.headers['x-test-user']),user_permission:req.headers['x-test-role']||'staff'};},
  currentSessionDbId:req=>req.headers['x-test-session']||'session',
  requirePlainObject(value){if(!value||typeof value!=='object'||Array.isArray(value))throw this.httpError(400,'bad object');return value;},
  readJsonBody:async req=>{let raw='';for await(const chunk of req){raw+=chunk;if(raw.length>4096)throw web.httpError(413,'large');}return JSON.parse(raw);},
  sendJson:(res,status,body)=>{res.writeHead(status,{'content-type':'application/json'});res.end(JSON.stringify(body));}};
const registry=register(router,{web,now:()=>process.argv.includes('--serve')?Date.now():clock});
const server=http.createServer(async(req,res)=>{
  try{const fn=routes.get(req.url);if(!fn)throw web.httpError(404,'not found');await fn(req,res);}
  catch(error){web.sendJson(res,error.statusCode||500,{ok:false,error:error.message});}
});
server.listen(0,'127.0.0.1',async()=>{
  const base='http://127.0.0.1:'+server.address().port;
  if(process.argv.includes('--serve')){console.log(base);return;}
  async function call(path,body={},lease=null,user=1,sid='device',extra={}) {
    const res=await fetch(base+'/api/srtp/remote'+path,{method:'POST',headers:{'content-type':'application/json','x-test-user':String(user),'x-test-session':sid,...(lease?{'x-srtp-lease':lease}:{}),...extra},body:JSON.stringify(body)});
    return {status:res.status,...await res.json()};
  }
  try {
    assert.equal((await call('/device/open',{},null,1,'d',{'x-test-role':'user'})).status,403);
    assert.equal((await call('/device/open',{},null,1,'d',{origin:'https://evil.example'})).status,403);
    assert.equal((await call('/device/open',{},null,1,'d',{'content-type':'text/plain'})).status,415);
    assert.equal((await call('/controller/open')).status,412);
    const d=(await call('/device/open')).lease;assert.ok(d);
    assert.equal((await call('/device/poll',{state:null},d)).status,400);
    assert.equal((await call('/device/open')).status,409);
    assert.equal((await call('/device/poll',{},d,1,'other')).status,410);
    const state={ready:true,camera_active:true,context:'context-a',remaining:55};
    await call('/device/poll',{state},d);
    const w=(await call('/controller/open',{},null,1,'web')).lease;assert.ok(w);
    assert.equal((await call('/controller/poll',{},w,1,'web')).state.remaining,55);
    assert.equal((await call('/controller/open',{},null,1,'web')).status,409);
    assert.equal((await call('/controller/poll',{},w,2,'web')).status,410);
    for(const bad of [0,61,2.5,'3'])assert.equal((await call('/commands',{id:'bad_dur_1234567890',action:'reading',context:'context-a',prepare:3,duration:bad},w,1,'web')).status,400);
    const command={id:'command_1234567890',action:'reading',context:'context-a',prepare:3,duration:12};
    assert.equal((await call('/commands',command,w,1,'web')).state,'queued');
    assert.equal((await call('/commands',command,w,1,'web')).state,'queued');
    assert.equal(registry.slots.get(1).commands.size,1);
    assert.equal((await call('/commands',{...command,action:'target'},w,1,'web')).status,409);
    assert.equal((await call('/commands',{...command,duration:15},w,1,'web')).status,409);
    assert.equal((await call('/commands',{...command,id:'another_1234567890'},w,1,'web')).status,409);
    const delivered=(await call('/device/poll',{state},d)).commands;
    assert.equal(delivered.length,1);assert.equal(delivered[0].duration,12);
    assert.equal((await call('/device/authorize',{id:command.id},d)).status,200);
    assert.equal((await call('/device/authorize',{id:command.id},d)).status,409);
    await call('/device/poll',{state,acks:[{id:command.id,state:'saved',result:{batch_id:'batch',frames:50,valid_frames:40}}]},d);
    assert.equal((await call('/controller/poll',{},w,1,'web')).commands[0].state,'saved');
    const w2=(await call('/controller/open',{resume:w},null,1,'web')).lease;
    assert.notEqual(w,w2);assert.equal((await call('/controller/poll',{},w,1,'web')).status,410);
    const c2={...command,id:'expire_1234567890'};
    await call('/commands',c2,w2,1,'web');clock+=6000;
    assert.equal((await call('/device/poll',{state},d)).commands.length,0);
    assert.equal((await call('/controller/poll',{},w2,1,'web')).commands.at(-1).state,'expired');
    const c3={...command,id:'context_1234567890'};
    await call('/commands',c3,w2,1,'web');await call('/device/poll',{state:{...state,context:'new'}},d);
    assert.equal((await call('/device/authorize',{id:c3.id},d)).status,409);
    const w3=(await call('/controller/open',{takeover:true},null,1,'web-new')).lease;
    assert.equal((await call('/controller/poll',{},w2,1,'web')).status,410);assert.ok(w3);
    const d2=(await call('/device/open',{takeover:true,protocol:2},null,1,'device-new')).lease;
    assert.equal((await call('/device/poll',{},d)).status,410);assert.ok(d2);
    const tick=async(predicate)=>{
      for(let i=0;i<100;i++){if(predicate())return;await new Promise(r=>setTimeout(r,10));}
      assert.fail('long poll did not register');
    };
    const evalId='a'.repeat(32),evalState={...state,ready:false,evaluation:true,evaluation_id:evalId};
    await call('/device/state',{state:evalState},d2,1,'device-new');
    const controller=await call('/controller/open',{resume:w3},null,1,'web-new');
    const w4=controller.lease;
    const slot=registry.slots.get(1);
    const waiting=call('/device/wait',{},d2,1,'device-new');
    const watching=call('/controller/wait',{cursor:controller.cursor},w4,1,'web-new');
    await tick(()=>slot.waiters.device&&slot.waiters.control);
    assert.equal((await call('/controller/wait',{cursor:controller.cursor},w4,1,'web-new')).status,409);
    assert.equal((await call('/commands',{...command,id:'blocked_capture_123456'},w4,1,'web-new')).status,409);
    const mark={id:'mark_123456789012',action:'annotate',context:state.context,evaluation_id:evalId,label:'READING'};
    assert.equal((await call('/commands',{...mark,evaluation_id:'b'.repeat(32)},w4,1,'web-new')).status,409);
    assert.equal((await call('/commands',mark,w4,1,'web-new')).state,'queued');
    assert.equal((await waiting).commands[0].label,'READING');
    assert.equal((await watching).commands.at(-1).id,mark.id);
    assert.equal((await call('/device/authorize',{id:mark.id},d2,1,'device-new')).status,200);
    assert.equal((await call('/device/authorize',{id:mark.id},d2,1,'device-new')).status,409);
    const current=await call('/controller/wait',{},w4,1,'web-new');
    const receipt=call('/controller/wait',{cursor:current.cursor},w4,1,'web-new');
    await tick(()=>slot.waiters.control);
    await call('/device/state',{state:{...evalState,label:'READING'},acks:[{id:mark.id,state:'applied',apply_ms:12}]},d2,1,'device-new');
    assert.equal((await receipt).commands.at(-1).apply_ms,12);
    assert.equal((await call('/commands',mark,w4,1,'web-new')).state,'applied');
    const stale={...mark,id:'stale_123456789012'};
    await call('/commands',stale,w4,1,'web-new');
    await call('/device/state',{state:{...evalState,evaluation_id:'c'.repeat(32)}},d2,1,'device-new');
    assert.equal((await call('/device/authorize',{id:stale.id},d2,1,'device-new')).status,409);
    const latest=await call('/controller/wait',{},w4,1,'web-new');
    const beforeTakeover=call('/controller/wait',{cursor:latest.cursor},w4,1,'web-new');
    await tick(()=>slot.waiters.control);
    const w5=(await call('/controller/open',{takeover:true},null,1,'another-phone')).lease;
    assert.equal((await beforeTakeover).status,410);
    const beforeRefresh=await call('/controller/wait',{},w5,1,'another-phone');
    const refreshing=call('/controller/wait',{cursor:beforeRefresh.cursor},w5,1,'another-phone');
    await tick(()=>slot.waiters.control);
    const refreshed=await call('/controller/open',{resume:w5},null,1,'another-phone');
    await tick(()=>!slot.waiters.control);
    assert.equal((await refreshing).status,410);
    clock+=21000;assert.equal((await call('/commands',{...command,id:'offline_1234567890'},refreshed.lease,1,'another-phone')).status,412);
    console.log('PASS: legacy capture, duration, long waits and wake-up, annotation validation, dedup, receipts and takeover');
  } catch(error){console.error(error);process.exitCode=1;}
  finally{server.closeAllConnections();server.close();}
});
