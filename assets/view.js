'use strict';
const $ = id => document.getElementById(id);
const scenarios = {
  startup: ['启动即注视', '没有先读谱，系统不会接受目标请求。'],
  glance: ['短暂扫视', '目标只出现了 3 帧，未达到 0.5 秒的停留要求。'],
  hold: ['持续注视', '第 1 秒开始注视，到 1.5 秒发出请求。持续注视不会重复翻页。'],
  lost: ['追踪中断', '未知帧打断连续计时。中断前后的两段时间不能相加。'],
  repeat: ['两次注视', '重新读谱并等待冷却结束后，第二次注视才会触发。']
};
const colors = {READING:'#117e76', TARGET:'#ef9462', UNKNOWN:'#a6b9be'};
function showCase(name) {
  const row = results.cases[name];
  for (const button of $('tabs').children)
    button.setAttribute('aria-pressed', button.dataset.case === name);
  $('caseTitle').textContent = scenarios[name][0];
  $('count').textContent = '模拟完成 ' + row.completed + ' 次';
  $('reason').textContent = scenarios[name][1];
  const step = 610 / row.labels.length;
  const lines = row.labels.map((label,i) =>
    '<rect x="'+(25+i*step)+'" y="36" width="'+(step+.2)+'" height="26" fill="'+colors[label]+'"/>');
  for (const time of row.events) {
    const x = 25 + step * time * 10;
    lines.push('<path d="M'+x+' 23v47" stroke="#102f39" stroke-width="3"/>'+textAt(x,18,time.toFixed(1)+' s'));
  }
  $('trace').innerHTML = lines.join('') + textAt(25,88,'0 s') + textAt(635,88,row.labels.length/10+' s');
  $('states').textContent = row.phases.join(' → ') + (row.completed ? '  ·  ' + row.duration + ' ms / 次' : '');
}
function textAt(x,y,label,size=17) {
  return '<text x="'+x+'" y="'+y+'" text-anchor="middle" font-size="'+size+'" fill="#102f39">'+label+'</text>';
}
function showScale() {
  const f = results.frames[Number($('scale').value)-80];
  orbit(f);
  $('pct').textContent = f.scale + '%';
  $('rms').textContent = f.rms.toFixed(4)+' px';
  $('error').textContent = (100*Math.abs(f.distance/f.truth-1)).toFixed(2)+'%';
  $('angle').textContent = f.angle.toFixed(3)+'°';
  let svg = '<rect x="4" y="7" width="285" height="165" fill="#102f39" rx="6"/>';
  for (const key of ['observed','projected']) {
    const observed = key === 'observed';
    for (const [u,v] of f[key]) {
      svg += '<circle cx="'+(145+(u-640)*.66)+'" cy="'+(102+(v-360)*.66)+'" '+
        (observed ? 'r="6" fill="none" stroke="#ff9868" stroke-width="2"' : 'r="2.6" fill="#a4ffed"')+'/>';
    }
  }
  svg += textAt(146,199,'橙圈为观测，绿点为重投影',16);
  for (const [value,y,color,label] of [[f.truth,49,'#117e76','真实距离'],[f.distance,131,'#cd582d','估计距离']]) {
    svg += textAt(374,y-10,label)+textAt(606,y-10,value.toFixed(2))+
      '<rect x="337" y="'+y+'" width="'+(value*3.6)+'" height="20" fill="'+color+'" rx="3"/>';
  }
  $('projection').innerHTML = svg + textAt(483,199,'距离单位与模板一致',16);
}
for (const [key, [title]] of Object.entries(scenarios)) {
  const button = document.createElement('button');
  button.textContent = title;
  button.dataset.count = results.cases[key].completed + ' 次';
  button.dataset.case = key;
  button.onclick = () => showCase(key);
  $('tabs').append(button);
}
const names = {ideal:'理想投影',noise:'像素噪声',outliers:'噪声与离群点',size110:'尺度 +10%',focal110:'焦距 +10%',shape:'深度形变'};
for (const [key,row] of Object.entries(results.benchmark)) {
  const [angle,,distance,rms] = row.median_p95[0];
  const tr = $('rows').insertRow();
  for (const value of [names[key],row.accepted+'/'+row.total,angle.toFixed(3)+'°',distance.toFixed(3)+'%',rms.toFixed(3)])
    tr.insertCell().textContent = value;
}
function orbit(f) {
  const phi = Number($('yaw').value)*Math.PI/180;
  $('rot').textContent = $('yaw').value+'°';
  const c = Math.cos(phi), s = Math.sin(phi);
  // Orthographic view around a fixed midpoint, with a 21-degree elevation.
  function map([x,y,z]) {
    const u = x*c + (z-30)*s, v = (z-30)*c - x*s;
    return [330+u*5.1, 144+5.1*(v*.36-y*.933)];
  }
  function line(a,b,color,width=1) {
    return '<path d="M'+map(a)+' L'+map(b)+'" stroke="'+color+'" stroke-width="'+width+'"/>';
  }
  function dot(p,color,size) {
    const [x,y]=map(p);
    return '<circle cx="'+x+'" cy="'+y+'" r="'+size+'" fill="'+color+'"/>';
  }
  let svg='';
  for (let n=-10;n<=10;n+=5) svg+=line([n,-6,-5],[n,-6,85],'#c4dbd6');
  for (let n=-5;n<=85;n+=5) svg+=line([-10,-6,n],[10,-6,n],'#c4dbd6');
  for (const [p,color] of [[f.center,'#117e76'],[f.fitted,'#cd582d']]) {
    svg+=line([0,0,0],p,color,1.5);
    svg+=dot(p,color,p===f.center?8:4);
  }
  for(const p of results.points) svg+=dot(p,'#102f39',3.5);
  $('orbit').innerHTML=svg+textAt(330,292,'深色为模板点，绿色为真实相机，橙色为估计相机',17);
}
$('yaw').oninput = showScale;
$('scale').oninput = showScale;
showCase('hold');
showScale();
