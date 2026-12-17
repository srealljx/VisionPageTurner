// Browser-only teaching fixture. Nothing leaves this page.
const srtpRemote = (() => {
  const state = {ready:true,context:'offline',person:'合成演奏者',glasses:'yes',
    setup:'正面机位',evaluation_id:'example',message:'可开始采集'};
  let current=null, start=0;
  function snapshot() {
    if(current && current.state==='delivered'){
      const elapsed=(performance.now()-start)/1000;
      const left=current.prepare+current.duration-elapsed;
      Object.assign(state,{remaining:left,phase:elapsed<current.prepare?'preparing':'collecting'});
      if(left<=0){
        Object.assign(state,{phase:'saved',ready:true,collecting:false});
        const frames=current.duration*10;
        Object.assign(current,{state:'saved',result:{batch_id:'DEMO',valid_frames:frames-1,frames}});
      }
    }
    return {online:true,device_name:'模拟电脑',lease:'offline',state,commands:current?[current]:[]};
  }
  return {key:'offline',enter:async()=>snapshot(),async api(route,data){
    if(route!=='/commands')return snapshot();
    if(data.id===current?.id)return current;
    current={...data,state:'delivered'};
    if(data.action==='annotate'){
      state.label=data.label;
      current.state='applied';
    }else if(data.action==='cancel'){
      Object.assign(state,{phase:'cancelled',collecting:false,ready:true});
      current.state='cancelled';
    }else{
      start=performance.now();
      Object.assign(state,{phase:'preparing',ready:false,collecting:true});
    }
    return current;
  }};
})();
if(document.getElementById('training-content')){
  const now='2026-12-17T08:12:00Z';
  const jobs=['头眼联合特征 · 合成示例','基础六维 · 合成示例'].map((name,i)=>({
    name,id:'DEMO-00'+(2-i),created_at:now,status:'succeeded',request:{scheme:i?'A':'D'},
    result:{glasses:i?'no':'yes',selection:{eligible_reading:180,eligible_target:180},
      evaluation:{splits:{validation:{frames:120,unknown_frames:6},test:{frames:240,unknown_frames:13}}}}
  }));
  const models=[{id:jobs[0].id,name:jobs[0].name,glasses:'yes',published_at:now}];
  window.fetch=async path=>({ok:true,status:200,json:async()=>path.endsWith('/jobs')?{jobs}:{models}});
}
