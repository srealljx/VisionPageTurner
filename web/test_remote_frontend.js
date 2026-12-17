'use strict';
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('node:assert/strict');
const {webcrypto}=require('crypto');
const {performance}=require('node:perf_hooks');
const read=name=>fs.readFileSync(path.join(__dirname,'site',name),'utf8');
function node(){return {textContent:'',className:'',disabled:false,hidden:false,value:'',dataset:{},
  setAttribute(){},removeAttribute(){},addEventListener(name,fn){this[name]=fn;}};}
async function main(){
  const elements=new Map();const el=id=>{if(!elements.has(id))elements.set(id,node());return elements.get(id);};
  let calls=[],destination='',failure=null;
  const context=vm.createContext({document:{getElementById:el},location:{assign:x=>destination=x},
    confirm:()=>false,srtpRemote:{async enter(){if(failure)throw failure;return {lease:'web'};}}});
  vm.runInContext(read('srtp-entry.js'),context);
  const link=el('srtp-entry');
  await link.click({preventDefault(){},currentTarget:link});assert.equal(destination,'/srtp-remote.html');
  destination='';failure=Object.assign(new Error('电脑未连接'),{status:412});
  await link.click({preventDefault(){},currentTarget:link});assert.equal(destination,'');assert.equal(el('srtp-entry-msg').textContent,'电脑未连接');
  const storage=new Map();
  const preferences=new Map([['srtp.remote.capture-timing.v1','{"prepare":5,"duration":15}']]);
  const docHandlers={};
  const fakeDoc={getElementById:el,visibilityState:'visible',addEventListener:(key,fn)=>{docHandlers[key]=fn;}};
  let acquired=0,released=0;
  const wakeLock={async request(type){
    assert.equal(type,'screen');acquired++;
    return {released:false,addEventListener(){},async release(){this.released=true;released++;}};
  }};
  el('keep-awake').checked=true;
  const current={online:true,device_name:'测试电脑',state:{ready:true,context:'ctx',person:'测试',glasses:'yes',phase:'idle',message:'可开始采集'},commands:[]};
  const relay={key:'test',async enter(){return {lease:'current',...current};},async api(endpoint,body){calls.push([endpoint,body]);
    if(endpoint==='/commands'){current.commands=[{id:body.id,state:'queued'}];return {state:'queued'};}return current;}};
  const ui=vm.createContext({document:fakeDoc,window:{addEventListener(){}},navigator:{wakeLock},srtpRemote:relay,confirm:()=>false,crypto:webcrypto,performance,
    localStorage:{getItem:k=>preferences.get(k),setItem:(k,v)=>preferences.set(k,v)},
    sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
    setTimeout:()=>1,clearTimeout(){}});
  vm.runInContext(read('srtp-remote.js'),ui);await new Promise(resolve=>setImmediate(resolve));
  assert.equal(el('prepare').value,'5');assert.equal(el('duration').value,'15');
  assert.equal(acquired,1);assert.equal(el('wake-status').textContent,'已开启');
  fakeDoc.visibilityState='hidden';docHandlers.visibilitychange();
  assert.equal(released,1);
  fakeDoc.visibilityState='visible';docHandlers.visibilitychange();
  await new Promise(resolve=>setImmediate(resolve));assert.equal(acquired,2);
  assert.equal(el('reading').disabled,false);assert.equal(el('cancel').disabled,true);
  el('prepare').value='3';el('duration').value='0';el('notes').value='test';await el('reading').onclick();
  assert.equal(calls.filter(x=>x[0]==='/commands').length,0);assert.match(el('result').textContent,/1 至 60/);
  el('duration').value='10';await el('reading').onclick();
  const sent=calls.filter(x=>x[0]==='/commands');
  assert.equal(sent.length,1);assert.equal(sent[0][1].duration,10);assert.equal(el('reading').disabled,true);
  assert.deepEqual(JSON.parse(preferences.get('srtp.remote.capture-timing.v1')),{prepare:3,duration:10});
  current.state={...current.state,ready:false,collecting:true,remaining:3,phase:'collecting'};
  await vm.runInContext('poll()',ui);assert.equal(el('cancel').disabled,false);assert.match(el('progress').textContent,/正在采集/);
  current.state={...current.state,collecting:false,saving:false,phase:'saved'};
  current.commands=[{id:'saved-id',state:'saved',result:{batch_id:'batch-123',valid_frames:40,frames:50}}];
  await vm.runInContext('poll()',ui);assert.match(el('result').textContent,/batch-123/);assert.match(el('result').textContent,/40\/50/);
  current.cursor='cursor';current.state={...current.state,evaluation_id:'a'.repeat(32),ready:false,label:null};
  await vm.runInContext('poll()',ui);
  assert.equal(el('annotation').hidden,false);assert.equal(el('mark-target').disabled,false);
  await el('mark-target').onclick();
  const mark=calls.filter(x=>x[0]==='/commands').at(-1)[1];
  assert.equal(mark.action,'annotate');assert.equal(mark.label,'TARGET');assert.equal(mark.evaluation_id,'a'.repeat(32));
  assert.equal(el('mark-target').disabled,true);assert.equal(el('reading').disabled,true);
  current.commands=[{id:mark.id,action:mark.action,state:'applied',label:'TARGET',apply_ms:12}];
  current.state={...current.state,label:'TARGET'};
  await vm.runInContext('poll()',ui);
  assert.equal(calls.at(-1)[0],'/controller/wait');
  assert.match(el('result').textContent,/电脑已应用标注/);assert.match(el('result').textContent,/12 毫秒/);
  assert.equal(el('mark-target').disabled,false);
  relay.api=async()=>{throw Object.assign(new Error('已被接管'),{status:410});};
  await vm.runInContext('poll()',ui);assert.equal(el('reading').disabled,true);assert.match(el('connection').textContent,/已被接管/);
  assert.equal(released,2);
  console.log('PASS: relay entry, offline gate, controls/phase, one command, saved receipt, takeover disables controls');
}
main().catch(error=>{console.error(error);process.exitCode=1;});
