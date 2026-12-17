'use strict';
document.getElementById('srtp-entry').addEventListener('click',async event=>{
  event.preventDefault();const link=event.currentTarget,msg=document.getElementById('srtp-entry-msg');
  if(link.dataset.busy)return;link.dataset.busy='1';link.setAttribute('aria-disabled','true');
  msg.textContent='正在检查账号、应用连接和控制会话…';
  try {
    try {await srtpRemote.enter();}
    catch(error) {if(error.status!==409||!confirm('已有网页控制会话。是否接管？旧网页将失去控制权。'))throw error;await srtpRemote.enter(true);}
    location.assign('/srtp-remote.html');
  } catch(error) {msg.textContent=error.message||'连接失败，请重试';}
  finally {delete link.dataset.busy;link.removeAttribute('aria-disabled');}
});
