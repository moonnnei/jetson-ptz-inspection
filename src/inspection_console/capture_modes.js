'use strict';
window.CaptureModes=(()=>{
  let signature=null,currentMap=null,touched=false;
  function selected(){return document.getElementById('capture-mode')?.value||'daily';}
  async function retry(ids){
    await act('/api/annotations/retry',{map_id:mapId,queue_ids:ids},'已为失败项建立新的复检尝试，保留原编号与历史。');
  }
  function update(s,scene){
    const select=document.getElementById('capture-mode'),root=document.getElementById('registration-retries');
    if(!select||!root)return;
    if(currentMap!==scene){currentMap=scene;touched=false;signature=null;}
    const busy=Boolean(s.runtime.active_job||s.runtime.stop_pending||s.schedule.enabled||s.manual_control.active||
      s.scene_initialization?.active||s.automatic_registration?.active||
      s.automatic_registration?.queued&&!s.automatic_registration?.paused);
    if(!touched&&document.activeElement!==select)select.value=s.schedule.capture_mode||'daily';
    select.disabled=busy;
    document.getElementById('capture-mode-note').textContent=selected()==='daily'?
      '清晰的相邻仪表共用新画面、分别裁剪；未通过的表自动回原预置位补拍。':'逐表到预置位、拍摄并展示过程。';
    const failed=(s.automatic_registration?.failed_items||[]).filter(f=>f.map_id===scene);
    const key=JSON.stringify([scene,failed,busy]);if(signature===key)return;signature=key;
    root.replaceChildren();root.hidden=!failed.length;if(!failed.length)return;
    root.append(el('strong','待复检 '+failed.length+' 项'));
    const all=button('仅重试失败项',()=>retry(failed.map(f=>f.queue_id)));all.disabled=busy;root.append(all);
    failed.forEach(f=>{
      const row=el('div',null,'workbench-candidate');
      if(f.image){const img=el('img');img.src='/images/'+encodeURIComponent(f.image);img.alt=f.name+' 最近诊断图';img.width=160;img.loading='lazy';row.append(img);}
      const text=el('div');text.append(el('strong',f.name),el('small','第 '+f.attempt_number+' 次未通过'),el('p',f.reason));
      const again=button('重新复检',()=>retry([f.queue_id]));again.disabled=busy;text.append(again);
      if(f.candidate_id)text.append(button('在全景查看',()=>{if(typeof Workbench!=='undefined')Workbench.focus(f.candidate_id,{scroll:true});}));
      row.append(text);root.append(row);
    });
  }
  document.addEventListener('DOMContentLoaded',()=>document.getElementById('capture-mode')?.addEventListener('change',()=>{
    touched=true;update(state,mapId);
  }));
  return {selected,update};
})();
