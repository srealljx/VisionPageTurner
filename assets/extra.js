'use strict';
const runs = results.replay.runs;
const explanations = [
  '短暂停留也能触发。第 2.25 秒发生一次误触，三次目标都命中。',
  '扫视没有触发。最后一次注视被未知帧打断，重新计时后在第 25 秒触发。',
  '门槛提高后，第一次注视太短，第三次被中断，只有中间一次命中。'
];
function chooseReplay(index) {
  Array.from($('choices').children).forEach((b,i)=>b.setAttribute('aria-pressed', i===index));
  Array.from($('scores').children).forEach((tr,i)=>tr.classList.toggle('selected',i===index));
  const data = results.replay;
  const run = data.runs[index];
  const x = t => 95 + t * 17;
  let svg = textAt(45,47,'标注') + textAt(45,76,'预测');
  for (let j=0;j<2;j++) {
    data.samples.forEach((pair,i)=>{
      const color = {TARGET:'#08766d',UNKNOWN:'#c74320',READING:'#b8d6d0'}[pair[j]];
      svg += '<rect x="'+x(i/data.fps)+'" y="'+(33+j*29)+'" width="'+(17/data.fps+.15)+'" height="18" fill="'+color+'"/>';
    });
  }
  for (const event of run.events) {
    const pos = x(event.time);
    svg += '<path d="M'+pos+' 31l-6 -10h12Z" fill="'+(event.correct?'#08766d':'#bf4521')+'"/>';
    svg += textAt(pos,16,event.time+'s',16);
  }
  for (let i=0;i<=32;i+=8) svg += textAt(x(i),104,i+'s',15);
  $('events').innerHTML=svg;
  $('story').textContent=explanations[index];
}
runs.forEach((r,i)=>{
  const button=document.createElement('button');
  button.textContent=r.dwell.toFixed(2)+' s';
  button.onclick=()=>chooseReplay(i);
  $('choices').append(button);
  const tr=$('scores').insertRow();
  for (const v of [button.textContent, r.hit_trials+'/'+r.target_trials, r.false_triggers,
                   r.missed_trials, (r.mean_latency_seconds*1000).toFixed(0)+' ms']) tr.insertCell().textContent=v;
});
chooseReplay(1);
const screens = [
 ['turn.gif','联动录屏','源码版 · 模拟读谱、目标注视、设备执行与完成回执。'],
 ['daily.png','日常','日常模式 · 识别暂停时，可以先确认摄像头、档案和输出方式。'],
 ['capture.png','采集','采集模式 · 为读谱和翻页目标分别收集校准样本。'],
 ['recognition.png','识别','实时识别 · 画面和检测结果由测试程序合成。'],
 ['evaluation.png','评估','独立评估 · 操作者给出真实意图标签，用于对照预测。'],
 ['device.png','设备','源码版 · C 模拟器进入保持阶段。曲线表示指令脉宽。'],
 ['pose.gif','三维实验室','研究程序 · 合成轨迹下，左侧显示重投影，右侧显示相机相对位置。']
];
function chooseScreen(i) {
  const [file,label,description]=screens[i];
  $('shot').src='assets/screens/'+file;
  $('shot').alt=label;
  $('caption').textContent=description;
  Array.from($('switcher').children).forEach((b,j)=>b.setAttribute('aria-pressed',i===j));
}
screens.forEach(([,label],i)=>{
  const b=document.createElement('button');
  b.textContent=label;
  b.onclick=()=>chooseScreen(i);
  $('switcher').append(b);
});
chooseScreen(matchMedia('(prefers-reduced-motion: reduce)').matches ? 3 : 0);
