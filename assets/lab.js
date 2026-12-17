const byId = id=>document.getElementById(id);
function point(){
  const x=+byId('position').value,y=+byId('offset').value;
  const [label,s,r,why]=trials.calibration.grid[y][x];
  byId('progressText').value=x*2+'%';
  byId('driftText').value=(y*.4).toFixed(1)+'°';
  byId('dot').setAttribute('cx',35+x*8.6);
  byId('dot').setAttribute('cy',127-y*5.5);
  byId('line').setAttribute('d','M'+(35+x*8.6)+' 127v-'+y*5.5);
  byId('verdict').textContent={TARGET:'翻页区',READING:'读谱区',UNKNOWN:'拒判'}[label];
  byId('detail').textContent='投影 '+s+'　偏离 '+r+'　'+(why||'符合示范动作');
}
function compare(){
  const data=trials[byId('group').value],scope=byId('scope').value.split('.');
  const rows=byId('rows');
  rows.replaceChildren();
  for(const [key,name] of Object.entries({model:'原六维',head:'仅头部',eyes:'仅眼部',fixed:'固定组合',two_point:'联合双点'})){
    const v=scope.reduce((a,b)=>a[b],data[key]);
    const card=document.createElement('div');
    card.className='metric';
    card.innerHTML='<div class="rail"><b>'+name+'</b><strong>命中 '+v.hits+' / '+v.targets+'</strong></div>'+
      '<div class="meter"><div style="width:'+100*v.hits/v.targets+'%"></div></div><small>固定误触 '+v.false+
      '　拒判 '+(v.unknown_fraction*100).toFixed(1)+'%　相机绕动触发 '+v.camera_events+' / '+v.targets/2+'</small>';
    rows.append(card);
  }
  byId('finding').textContent=byId('group').value==='frozen'?'冻结组中，原六维的固定机位误触全部来自单眼异常。联合双点增加双眼一致性检查，拒判也更多。':'验证组中，联合双点在一个仅头动样例里漏触。失跟打断了读谱确认，随后看向目标也没有触发。';
}
function fault(){
  const [key,description]=[
    ['lost_ack_never_retries_turn','回复被过滤后，主机保留待确认编号。第二次尝试被拦截，线上只有一条 TURN。'],
    ['firmware_duplicate_done_does_not_repeat_motion','同一条 TURN 再次到达。控制器回报 DONE，没有第二次去程。'],
    ['reset_during_motion','发出 TURN 后设备复位。主机将动作结果标为未知。'],
    ['motion_timeout_blocks_next_request','人为把等待时间缩短至 0.1 秒。超时后阻止下一次动作。'],
    ['fault_is_reported_and_prevents_new_motion','设备进入 FAULT，后续动作被阻止。'],
    ['full_cycle_and_increasing_ids','正常请求使用递增的编号。对照每次动作的发送与完成回执。']
  ][byId('case').selectedIndex];
  byId('explain').textContent=description;
  byId('wire').textContent=trials.faults[key].join('\n');
  byId('wire').scrollTop=byId('wire').scrollHeight;
}
for(const id of ['position','offset'])byId(id).oninput=point;
for(const id of ['group','scope'])byId(id).onchange=compare;
byId('case').onchange=fault;
point();compare();fault();
