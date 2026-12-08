'use strict';
window.MeterReadings=(()=>{
  let latest=null,busy=false,dialog=null,reference=null,importedGauge=null,correctionDialog=null,correctionRow=null;
  const $=id=>document.getElementById(id);
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
  const button=(text,action)=>{const n=el('button',text);n.type='button';n.addEventListener('click',action);return n;};
  const idle=()=>latest&&!latest.schedule?.enabled&&!latest.runtime?.active_job&&!latest.manual_control?.active&&
    !latest.automatic_registration?.active&&!latest.scene_initialization?.active;
  const statuses={pending:'读数中',unreadable:'不可读',uncalibrated:'未标定',error:'读数失败',cancelled:'读数已取消',not_run:'未读数',not_integrated:'未读数'};
  const reasons={range_required:'请填写量程和单位',zero_reference_not_confirmed:'需要确认零位参考图',
    pointer_outside_calibrated_range:'指针超出已标定范围',profile_or_preset_changed:'标定或机位已改变',
    reading_worker_interrupted:'读数任务被中断',profile_invalid:'参考图不能用于当前算法',
    insufficient_detail:'照片细节不足，请检查对焦、照明和仪表大小',
    reference_ticks_insufficient:'零位参考图中的刻度不足，需要更清晰的参考图',
    reference_arc_not_verified:'无法确认参考图的刻度弧，暂不输出数值',
    reference_pointer_pivot_inconsistent:'参考图的指针与转轴估计不一致，暂不输出数值',
    reference_zero_self_check_failed:'零位参考未通过自检，需要重新标定',
    registration_failed:'新照片与零位参考无法可靠对齐，请检查光照和机位',
    no_valid_pointer:'未找到可靠指针，暂不输出数值',
    round_scale_unconfirmed:'圆盘刻度未确认，请检查单位、刻度和反光。',
    power_factor_scale_unconfirmed:'未确认功率因数表两侧的 0.5、0.9 刻度。',
    dial_pointer_unconfirmed:'未找到可靠指针，请检查表盘是否清晰。',
    dial_pointer_ambiguous:'有多个疑似指针方向，请查看原图。',
    dial_pointer_outside_printed_scale:'指针超出已确认的刻度区间。'};
  const phaseLabels={leading:'超前',lagging:'滞后',unity:'等于 1'};
  const powerFactorUnit=unit=>/^cos\s*[φϕ]$/i.test((unit||'').trim());
  function formatted(value,unit,phase){
    const number=Number(value.toFixed(6));
    const display=unit?[number,unit].join(' '):String(number);
    return phase==='leading'||phase==='lagging'?display+'（'+phaseLabels[phase]+'）':display;
  }
  function reasonText(detail){
    const code=String(detail?.reason||'');
    if(reasons[code])return reasons[code];
    const parts=code.split(':');
    if(parts[0]==='profile_invalid')return reasons[parts[1]]||reasons.profile_invalid;
    if(parts[0]==='registration_failed')return reasons.registration_failed;
    return ['unreadable','error'].includes(detail?.status)?'本张照片未能可靠读数，请查看原图。':'';
  }
  function text(result){
    if(!result)return '尚无可读照片';
    if(result.reading_correction&&Number.isFinite(result.reading_correction.value))
      return formatted(result.reading_correction.value,result.reading_correction.unit,result.reading_correction.phase_direction);
    if(result.reading_status==='unreadable'&&Number.isFinite(result.reading_estimate?.value))
      return formatted(result.reading_estimate.value,result.reading_estimate.unit,result.reading_estimate.phase_direction);
    const detail=result.reading_detail||{},value=result.reading;
    if(['accepted','estimated'].includes(result.reading_status)&&typeof value==='number'&&Number.isFinite(value))
      return formatted(value,detail.unit,detail.phase_direction);
    return statuses[result.reading_status]||'未读数';
  }
  function card(row,canEdit){
    if(!latest?.capabilities?.reading)return null;
    const wrap=el('div',undefined,'meter-reading'),result=row.sourceResult,detail=result?.reading_detail||{};
    const value=el('strong',text(result),'meter-reading-value');value.setAttribute('aria-label','读数 '+text(result));
    wrap.append(value);const reason=reasonText(detail);
    if(reason&&!result?.reading_correction&&!result?.reading_estimate&&!['accepted','estimated'].includes(result?.reading_status))wrap.append(el('small',reason));
    if(row.photo?.nativeCrop&&result?.capture_id&&row.sourceJobId){
      const correct=button('修正',()=>openCorrection(row));correct.disabled=!idle()||busy;wrap.append(correct);
    }
    if(detail.diagnostic_image&&/^[a-f0-9]{64}\.png$/.test(detail.diagnostic_image)){
      const link=el('a','查看指针定位图');link.href='/images/'+detail.diagnostic_image;link.target='_blank';link.rel='noopener';wrap.append(link);
    }
    if(canEdit&&row.photo?.nativeCrop&&result?.status==='captured'&&row.sourceJobId&&row.asset){
      if(latest?.reading_runtime?.engine!=='square_fan_auto_v1'){
        const edit=button('读数标定',()=>open(row));edit.disabled=!idle()||busy;wrap.append(edit);
      }
    }
    return wrap;
  }
  async function mutate(path,body){
    busy=true;update(latest);
    try{const fresh=await request('/api/state');const answer=await request(path,{revision:fresh.revision,...body});await load(true);return answer;}
    finally{busy=false;update(latest);}
  }
  function openCorrection(row){
    if(!idle()||busy)return;correctionRow=row;
    const r=row.sourceResult,c=r.reading_correction,d=r.reading_estimate||r.reading_detail||{},automatic=r.reading_estimate?.value??r.reading;
    $('reading-correction-title').textContent=row.name+' · 修正读数';
    $('reading-correction-image').src='/images/'+row.photo.source;
    $('reading-correction-value').value=c?.value??automatic??'';
    $('reading-correction-unit').value=c?.unit??d.unit??row.asset?.reading_profile?.unit??'';
    const unit=$('reading-correction-unit');
    unit.readOnly=d.gauge_kind==='power_factor';
    $('reading-correction-direction').value=c?.phase_direction??d.phase_direction??'';
    showCorrectionDirection();
    const auto=Number.isFinite(automatic)?formatted(automatic,d.unit,d.phase_direction):'无自动数值';
    const source=r.reading_status==='estimated'||r.reading_estimate?'降级估算':r.reading_status==='accepted'?'自动计算':'未完成自动读数';
    $('reading-correction-source').textContent='自动结果：'+auto+'；来源：'+source+
      (d.degradation?'；降级原因：'+(reasonText({status:'unreadable',reason:d.degradation.original_reason})||d.degradation.original_reason||'几何证据不足'):'')+
      (Number.isFinite(d.degradation?.raw_value)?'；原始换算值：'+Number(d.degradation.raw_value.toFixed(3))+' '+(d.unit||''):'')+
      (Number.isFinite(d.precision_step)?'；估算步长：'+d.precision_step+' '+(d.unit||'')+'（不代表误差上限）':'')+
      (c?'；上次修正：'+new Date(c.recorded_at).toLocaleString('zh-CN',{hour12:false}):'');
    $('reading-correction-status').textContent='';$('reading-correction-reset').disabled=!c;
    correctionDialog.showModal();
  }
  function showCorrectionDirection(){
    const enabled=powerFactorUnit($('reading-correction-unit').value);
    const direction=$('reading-correction-direction');
    $('reading-correction-direction-label').hidden=!enabled;
    direction.required=enabled;
    direction.disabled=!enabled;
  }
  async function saveCorrection(reset=false){
    if(!correctionRow||!idle()||busy)return;
    const r=correctionRow.sourceResult;
    const payload={job_id:correctionRow.sourceJobId,capture_id:r.capture_id,reset};
    if(!reset){
      const raw=$('reading-correction-value').value.trim(),unit=$('reading-correction-unit').value.trim();
      if(!raw||!Number.isFinite(Number(raw))||!unit){$('reading-correction-status').textContent='请填写数值和单位';return;}
      Object.assign(payload,{value:Number(raw),unit});
      if(powerFactorUnit(unit))payload.phase_direction=$('reading-correction-direction').value;
    }
    try{await mutate('/api/reading/correct',payload);correctionDialog.close();correctionRow=null;toast(reset?'已恢复自动读数':'读数已修正');}
    catch(error){$('reading-correction-status').textContent=error.message;}
  }
  function open(row){
    if(!idle()||busy)return;reference=row;importedGauge=null;
    $('reading-gauge-import').value='';$('reading-range-max').readOnly=false;$('reading-unit').readOnly=false;$('reading-zero-confirmed').disabled=false;
    const profile=row.asset.reading_profile||{},same=profile.reference?.capture_id===row.sourceResult.capture_id;
    $('reading-reference-title').textContent=row.name+' · 读数参考图';
    $('reading-reference-image').src='/images/'+row.photo.source;
    $('reading-reference-time').textContent=new Date(row.photo.capturedAt).toLocaleString('zh-CN',{hour12:false});
    $('reading-range-max').value=profile.range_max??'';$('reading-unit').value=profile.unit??'';
    $('reading-zero-confirmed').checked=!!(same&&profile.zero_confirmed);
    $('reading-profile-note').textContent='当前仅支持起点为 0 的线性指针表。量程未知时留空；不确定零位时不要勾选。标定后仍需用已知非零读数验证精度。';
    dialog.showModal();
  }
  async function save(){
    if(!reference||!idle()||busy)return;
    if(importedGauge){
      const scale=importedGauge.scale,factor=importedGauge.display?.multiplier?.factor??1;
      try{
        await mutate('/api/reading/profile',{instrument_id:reference.id,job_id:reference.sourceJobId,capture_id:reference.sourceResult.capture_id,
          range_min:scale.range_min*factor,range_max:scale.range_max*factor,unit:importedGauge.display.unit,zero_confirmed:false,gauge_profile:importedGauge});
        dialog.close();reference=null;importedGauge=null;toast('通用试读档案已保存；后续照片独立读数，无需零位参考。');
      }catch(error){toast(error.message,true);}return;
    }
    const max=$('reading-range-max').value.trim(),unit=$('reading-unit').value.trim();
    if((max&&!unit)||(!max&&unit))return toast('请同时填写量程上限和单位，或同时留空。',true);
    const value=max?Number(max):null;if(max&&(!Number.isFinite(value)||value<=0))return toast('量程上限应为大于 0 的数。',true);
    try{
      await mutate('/api/reading/profile',{instrument_id:reference.id,job_id:reference.sourceJobId,capture_id:reference.sourceResult.capture_id,
        range_min:max?0:null,range_max:value,unit:unit||null,zero_confirmed:$('reading-zero-confirmed').checked});
      dialog.close();reference=null;toast('读数标定已保存。下一轮新图将按此标定试算，参考图本身不作验证。');
    }catch(error){toast(error.message,true);}
  }
  function setup(){
    correctionDialog=el('dialog',undefined,'reading-dialog');correctionDialog.id='reading-correction-dialog';
    const heading=el('h3');heading.id='reading-correction-title';
    const photo=el('img');photo.id='reading-correction-image';photo.alt='本次读数对应的仪表裁剪图';
    const source=el('p');source.id='reading-correction-source';
    const formCorrection=el('form');formCorrection.addEventListener('submit',e=>{e.preventDefault();return saveCorrection();});
    const val=el('input');val.id='reading-correction-value';val.type='number';val.step='any';val.required=true;
    const correctionUnit=el('input');correctionUnit.id='reading-correction-unit';correctionUnit.maxLength=12;correctionUnit.required=true;
    correctionUnit.addEventListener('input',showCorrectionDirection);
    const valueLabel=el('label','数值');valueLabel.append(val);const correctionUnitLabel=el('label','单位');correctionUnitLabel.append(correctionUnit);
    const direction=el('select');direction.id='reading-correction-direction';
    for(const [key,label] of Object.entries({'':'请选择',...phaseLabels})){
      const option=el('option',label);option.value=key;direction.append(option);
    }
    const directionLabel=el('label','功率因数方向');directionLabel.id='reading-correction-direction-label';directionLabel.append(direction);
    const correctionSave=el('button','保存');correctionSave.type='submit';
    const reset=button('恢复自动值',()=>saveCorrection(true));reset.id='reading-correction-reset';
    const correctionCancel=button('取消',()=>correctionDialog.close());
    const message=el('p');message.id='reading-correction-status';message.setAttribute('role','status');
    formCorrection.append(valueLabel,correctionUnitLabel,directionLabel,correctionSave,reset,correctionCancel,message);
    correctionDialog.append(heading,photo,source,formCorrection);document.body.append(correctionDialog);
    const panel=el('div',undefined,'reading-panel');panel.id='reading-panel';panel.hidden=true;
    const note=el('p','支持 A/V 方表、圆盘压力和温度表、6L2 功率因数表。自动读数显示在照片上方，点击“修正”可改本张结果。');
    const state=el('span');state.id='reading-runtime';
    const toggle=button('启用自动读数',async()=>{try{await mutate('/api/reading/config',{enabled:!latest.reading_runtime?.enabled,engine:'square_fan_auto_v1'});}catch(e){toast(e.message,true);}});toggle.id='reading-toggle';
    const run=button('读取本轮照片',async()=>{
      const mid=$('map-select')?.value,round=window.ResultGalleryModel.build(latest,mid).current.job;
      if(!round)return toast('请先采集新的一轮照片。',true);
      try{const answer=await mutate('/api/reading/run',{job_id:round.id});toast('已加入 '+(answer.result?.queued||answer.queued||[]).length+' 张照片。');}catch(e){toast(e.message,true);}
    });run.id='reading-run';panel.append(note,state,toggle,run);$('results-current').before(panel);
    dialog=el('dialog',undefined,'reading-dialog');dialog.id='reading-dialog';
    const title=el('h3');title.id='reading-reference-title';const image=el('img');image.id='reading-reference-image';image.alt='将作为零位参考的实际采集图';
    const stamp=el('p');stamp.id='reading-reference-time';const form=el('form');form.method='dialog';form.addEventListener('submit',e=>{e.preventDefault();save();});
    const max=el('input');max.id='reading-range-max';max.type='number';max.min='0';max.step='any';max.max='1000000000';
    const unit=el('input');unit.id='reading-unit';unit.maxLength=12;
    const zero=el('input');zero.id='reading-zero-confirmed';zero.type='checkbox';
    const maxLabel=el('label','量程上限（起点为 0）');maxLabel.append(max);const unitLabel=el('label','单位，例如 A、V');unitLabel.append(unit);
    const zeroLabel=el('label');zeroLabel.append(zero,document.createTextNode(' 我确认这张照片中的仪表示值为 0，可作为零位参考'));
    const upload=el('input');upload.id='reading-gauge-import';upload.type='file';upload.accept='.json,application/json';
    upload.addEventListener('change',async()=>{
      try{
        const file=upload.files?.[0];if(!file)return;if(file.size>100000)throw Error('档案过大');
        const p=JSON.parse(await file.text());
        if(p.schema!=='gauge-profile/2'||!p.scale||!p.display||p.source?.image_sha256!==reference?.sourceResult?.crop_sha256)
          throw Error('请导入使用当前这张原始裁剪图建立的 gauge-profile/2 档案。');
        if(!Number.isFinite(p.scale.range_min)||!Number.isFinite(p.scale.range_max)||!p.display.unit)throw Error('档案需要明确量程与单位。');
        importedGauge=p;$('reading-range-max').value=p.scale.range_max;$('reading-unit').value=p.display.unit;
        $('reading-range-max').readOnly=true;$('reading-unit').readOnly=true;$('reading-zero-confirmed').checked=false;$('reading-zero-confirmed').disabled=true;
        $('reading-profile-note').textContent='档案驱动试读：量程 '+p.scale.range_min+'～'+p.scale.range_max+' '+p.display.unit+'。无需仪表归零；这是未验收试算。修改量程请在电脑重新确认档案后导入。';
      }catch(error){importedGauge=null;toast(error.message,true);}
    });
    const uploadLabel=el('label','导入电脑生成的表型量程档案（可选，无需零位）');uploadLabel.append(upload);
    const legacy=button('改用旧零位算法',()=>{importedGauge=null;upload.value='';max.readOnly=false;unit.readOnly=false;zero.disabled=false;info.textContent='旧算法需要起点为0的量程与已确认零位。';});
    const info=el('p');info.id='reading-profile-note';
    const submit=el('button','保存标定');submit.type='submit';const cancel=button('返回',()=>dialog.close());
    form.append(uploadLabel,legacy,maxLabel,unitLabel,zeroLabel,info,submit,cancel);dialog.append(title,image,stamp,form);document.body.append(dialog);update(latest);
  }
  function update(state){
    latest=state;const panel=$('reading-panel');if(!panel)return;panel.hidden=!state?.capabilities?.reading;if(panel.hidden)return;
    const runtime=state.reading_runtime||{};$('reading-toggle').textContent=runtime.enabled?'暂停自动读数':'启用自动读数';
    $('reading-toggle').disabled=busy||!idle();$('reading-run').disabled=busy||!runtime.enabled;
    $('reading-runtime').textContent=runtime.enabled?(runtime.active?'正在读取 '+runtime.instrument_id:'自动读数已启用'):'自动读数已暂停';
  }
  document.addEventListener('DOMContentLoaded',setup);
  return {card,update,text,reasonText};
})();
