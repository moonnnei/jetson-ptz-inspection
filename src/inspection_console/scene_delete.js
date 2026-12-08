'use strict';
window.SceneDeletion=(()=>{
  let plan=null,saving=false;
  const idle=s=>s&&!busy&&!saving&&!s.schedule?.enabled&&!s.runtime?.active_job&&
    !s.runtime?.stop_pending&&!s.runtime?.stop_error&&!s.manual_control?.active&&!s.manual_control?.stop_error&&
    !s.scene_initialization?.active&&!s.automatic_registration?.active&&!s.automatic_registration?.stop_error&&
    !(s.automatic_registration?.queued&&!s.automatic_registration?.paused);
  function update(s,id){
    const button=$('scene-delete');if(button)button.disabled=!id||!idle(s);
    const confirm=$('scene-delete-confirm');
    if(confirm)confirm.disabled=saving||!plan||!$('scene-delete-agree').checked||!idle(s)||s.revision!==plan.revision;
    if(plan&&s&&s.revision!==plan.revision&&!saving)$('scene-delete-status').textContent='场景数据已更新，请关闭后重新预览删除范围。';
  }
  async function open(){
    if(!idle(state)||!mapId)return;
    const id=mapId;
    try{
      plan=await request('/api/maps/delete-preview',{revision:state.revision,map_id:id});
      $('scene-delete-title').textContent='删除场景档案';
      $('scene-delete-name').textContent=plan.title;
      $('scene-delete-id').textContent=plan.map_id;
      const n=plan.counts;
      $('scene-delete-summary').textContent=n.frames+' 个扫描视图、'+n.candidates+' 条候选、'+n.instruments+' 块仪表、'+n.unique_jobs+' 个采集任务将移出场景库。';
      $('scene-delete-schedule').textContent=plan.schedule_binding_cleared?'此场景的巡检配置绑定也将清除。':'其他场景的巡检配置保持原样。';
      $('scene-delete-agree').checked=false;$('scene-delete-status').textContent='删除后将生成可下载的元数据备份；图片文件和完整审计继续保留，不回收图片磁盘空间。';
      $('scene-delete-dialog').showModal();update(state,mapId);$('scene-delete-cancel').focus();
    }catch(error){plan=null;toast(error.message,true);}
  }
  async function submit(event){
    event.preventDefault();if(!plan||!idle(state)||!$('scene-delete-agree').checked)return;
    if(state.revision!==plan.revision){update(state,mapId);return;}
    saving=true;busy=true;update(state,mapId);
    try{
      const result=await request('/api/maps/delete',{revision:plan.revision,map_id:plan.map_id,confirm_map_id:plan.map_id,fingerprint:plan.fingerprint});
      if(typeof Initialization!=='undefined')Initialization.unfollow();
      mapId=null;frameId=null;selectedId=null;
      window.InspectionResults?.invalidateArchive?.();
      $('scene-delete-dialog').close();plan=null;
      const link=$('scene-delete-backup');link.href='/api/maps/deleted/'+result.result.archive_id;link.hidden=false;
      link.textContent='下载刚删除场景的元数据备份';
      await load(true);toast('场景已删除，其他场景保留；图片文件未删除。');
    }catch(error){
      $('scene-delete-status').textContent=error.message;toast(error.message,true);await load(true).catch(()=>{});
    }finally{saving=false;busy=false;update(state,mapId);}
  }
  document.addEventListener('DOMContentLoaded',()=>{
    $('scene-delete').addEventListener('click',open);
    $('scene-delete-form').addEventListener('submit',submit);
    $('scene-delete-cancel').addEventListener('click',()=>{if(!saving)$('scene-delete-dialog').close();});
    $('scene-delete-agree').addEventListener('change',()=>update(state,mapId));
    $('scene-delete-dialog').addEventListener('cancel',event=>{if(saving)event.preventDefault();});
    $('scene-delete-dialog').addEventListener('close',()=>{if(!saving)plan=null;});
    if(state)update(state,mapId);
  });
  return {update};
})();
