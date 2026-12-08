'use strict';
// A bounded multipart reader makes EOF and stalled frames observable. Native
// <img src=mjpeg> may silently retain a dead connection without an error event.
class LiveMultipartReader {
  constructor(){this.buffer=new Uint8Array(0);this.expected=null;this.sequence=null;}
  push(chunk){
    if(chunk.length>2097152||this.buffer.length+chunk.length>4194304)throw Error('oversized live frame');
    const joined=new Uint8Array(this.buffer.length+chunk.length);joined.set(this.buffer);joined.set(chunk,this.buffer.length);this.buffer=joined;
    let latest=null;
    while(true){
      if(this.expected===null){
        let end=-1;
        for(let i=0;i+3<this.buffer.length;i++)if(this.buffer[i]===13&&this.buffer[i+1]===10&&this.buffer[i+2]===13&&this.buffer[i+3]===10){end=i;break;}
        if(end<0){if(this.buffer.length>8192)throw Error('invalid live headers');break;}
        if(end>8192)throw Error('oversized live headers');
        const header=new TextDecoder().decode(this.buffer.subarray(0,end));
        const length=header.match(/^Content-Length:\s*(\d+)\s*$/mi),sequence=header.match(/^X-Source-Sequence:\s*(\d+)\s*$/mi);
        if(!/^Content-Type:\s*image\/jpeg\s*$/mi.test(header)||!length)throw Error('invalid live part');
        this.expected=Number(length[1]);this.sequence=sequence?Number(sequence[1]):null;
        if(!Number.isSafeInteger(this.expected)||this.expected<4||this.expected>2097152)throw Error('invalid live length');
        this.buffer=this.buffer.slice(end+4);
      }
      if(this.buffer.length<this.expected)break;
      const jpeg=this.buffer.slice(0,this.expected);
      if(jpeg[0]!==255||jpeg[1]!==216||jpeg[jpeg.length-2]!==255||jpeg[jpeg.length-1]!==217)throw Error('invalid live jpeg');
      latest={jpeg,sequence:this.sequence};this.buffer=this.buffer.slice(this.expected);this.expected=null;
    }
    return latest;
  }
}

// One live connection; retain at most one displayed and one decoding frame.
(() => {
  const node=id=>document.getElementById(id);
  const card=node('live-card'),image=node('live-image'),placeholder=node('live-placeholder');
  let mode='raw',paused=false,active=false,stopped=false,statusBusy=false;
  let timer=null,retryAt=0,currentStatus=null;
  let changingDirection=false;
  let rawController=null,generation=0,lastDecodedAt=0,lastPartAt=0,openedAt=0;
  let displayedURL=null,loadingURL=null,pendingFrame=null,loadingReceivedAt=0,decodedGeneration=-1;
  window.LiveView={ready:()=>!changingDirection&&wanted()&&active&&mode==='raw'&&currentStatus?.available&&decodedGeneration===generation&&lastDecodedAt>0&&Date.now()-lastDecodedAt<=1500,
    rotation:()=>currentStatus?.rotation||0,
    refresh:()=>update(),invalidate:()=>{lastDecodedAt=0;}};
  const badge=(text,ok=false)=>{node('live-badge').textContent=text;node('live-badge').className='badge '+(ok?'confirmed':'neutral');};
  const wanted=()=>!stopped&&!paused&&card.open&&!document.hidden;
  function disconnect(message,keepLast=false){
    generation++;if(rawController)rawController.abort();rawController=null;
    active=false;clearTimeout(timer);timer=null;
    pendingFrame=null;
    if(loadingURL&&loadingURL!==displayedURL)URL.revokeObjectURL(loadingURL);
    loadingURL=null;
    if(keepLast&&displayedURL){image.src=displayedURL;image.hidden=false;placeholder.hidden=true;}
    else{
      image.hidden=true;image.removeAttribute('src');
      if(displayedURL)URL.revokeObjectURL(displayedURL);displayedURL=null;lastDecodedAt=0;
      placeholder.hidden=false;placeholder.textContent=message;
    }
  }
  function retry(message='画面暂时中断，正在重连…'){
    retryAt=Date.now()+1000;disconnect(message,true);badge(displayedURL?'画面暂存 · 正在重连':'重连中');
  }
  function paintLatest(){
    if(!pendingFrame||loadingURL||!active||!wanted()||mode!=='raw')return;
    const frame=pendingFrame;pendingFrame=null;
    loadingReceivedAt=frame.receivedAt;
    loadingURL=URL.createObjectURL(new Blob([frame.jpeg],{type:'image/jpeg'}));
    image.src=loadingURL;
  }
  async function streamRaw(epoch){
    const controller=new AbortController();rawController=controller;let reader=null;
    try{
      const response=await fetch('/live.mjpg?view='+Date.now(),{cache:'no-store',signal:controller.signal});
      if(epoch!==generation)return;
      if(response.status===429)throw Error('实时监看连接已满，请关闭其他监看页面');
      if(!response.ok||!response.headers.get('Content-Type')?.startsWith('multipart/x-mixed-replace')||!response.body)throw Error('live stream unavailable');
      reader=response.body.getReader();const parser=new LiveMultipartReader();
      while(epoch===generation&&wanted()){
        const part=await reader.read();
        if(epoch!==generation)return;
        if(part.done)throw Error('live stream ended');
        const frame=parser.push(part.value);
        if(frame){lastPartAt=Date.now();frame.receivedAt=lastPartAt;pendingFrame=frame;paintLatest();}
      }
    }catch(error){if(epoch===generation&&wanted())retry(error.message.includes('连接已满')?error.message:undefined);}
    finally{
      if(reader)try{await reader.cancel();}catch(_){}
      controller.abort();if(rawController===controller)rawController=null;
    }
  }
  function show(){
    if(!wanted()||active||!currentStatus?.available||Date.now()<retryAt)return;
    active=true;openedAt=Date.now();lastPartAt=0;
    image.classList.toggle('rotate180',mode==='raw'&&currentStatus.rotation===180);
    if(mode==='raw')streamRaw(generation);
    else{image.hidden=false;placeholder.hidden=true;image.src='/live/detection.jpg?t='+Date.now();}
  }
  function choose(value){
    mode=value;retryAt=0;disconnect('正在切换画面…');
    node('live-raw').setAttribute('aria-pressed',String(mode==='raw'));
    node('live-detection').setAttribute('aria-pressed',String(mode==='detection'));
    node('live-caption').textContent=mode==='raw'?'实时画面不等待模型推理；显示的是 RTSP 视频最新帧。下方场景图和采集记录仍为历史照片。':'检测框与当前检测图来自同一帧；模型计算会使此模式落后于实时画面。';
    show();
  }
  image.addEventListener('load',()=>{
    if(!wanted()||!active)return;
    if(mode==='raw'){
      if(!loadingURL||image.src!==loadingURL)return;
      const previous=displayedURL;displayedURL=loadingURL;loadingURL=null;lastDecodedAt=loadingReceivedAt;decodedGeneration=generation;
      if(previous&&previous!==displayedURL)URL.revokeObjectURL(previous);
      image.hidden=false;placeholder.hidden=true;paintLatest();
    }
    badge(mode==='raw'?'实时画面':'检测画面',true);
    if(mode==='detection')timer=setTimeout(()=>{
      if(wanted()&&active)image.src='/live/detection.jpg?t='+Date.now();
    },300);
  });
  image.addEventListener('error',()=>{
    if(!active)return;
    retry();
  });
  node('live-raw').addEventListener('click',()=>choose('raw'));
  node('live-detection').addEventListener('click',()=>choose('detection'));
  node('live-rotation').addEventListener('change',async()=>{
    if(changingDirection)return;
    const select=node('live-rotation'),before=currentStatus?.rotation||0;
    changingDirection=true;select.disabled=true;
    try{
      if(typeof state==='undefined'||!state)throw Error('请等待页面加载');
      await request('/api/camera/orientation',{revision:state.revision,rotation:Number(select.value)});
      node('live-direction-note').textContent='安装方向已保存。新画面和后续采集统一使用此方向；历史图片未修改。请重新建图后巡检。';
      await update();
    }catch(error){select.value=String(before);node('live-direction-note').textContent=error.message;}
    finally{changingDirection=false;select.disabled=false;}
  });
  node('live-pause').addEventListener('click',()=>{
    paused=!paused;node('live-pause').textContent=paused?'恢复画面':'暂停画面';
    if(paused){disconnect('画面已暂停');badge('已暂停');}else{retryAt=0;show();}
  });
  node('live-fullscreen').addEventListener('click',async()=>{
    try{if(document.fullscreenElement)await document.exitFullscreen();else await node('live-stage').requestFullscreen();}
    catch(error){badge('浏览器未开启全屏');}
  });
  card.addEventListener('toggle',()=>{if(wanted())show();else disconnect(paused?'画面已暂停':'展开后继续监看');});
  document.addEventListener('visibilitychange',()=>{if(wanted())show();else disconnect('切回网页后恢复监看');});
  window.addEventListener('pagehide',()=>{stopped=true;disconnect('监看已关闭');});
  window.addEventListener('pageshow',()=>{stopped=false;update();});
  async function update(){
    if(active&&mode==='raw'&&wanted()&&
       (Date.now()-(lastPartAt||openedAt)>3000||Date.now()-Math.max(lastDecodedAt,openedAt)>3000))retry('超过三秒未显示新帧，正在重连…');
    if(statusBusy||stopped||document.hidden)return;
    statusBusy=true;
    const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),3500);
    try{
      const response=await fetch('/api/live/status',{cache:'no-store',signal:controller.signal});
      if(!response.ok)throw new Error('preview status');
      currentStatus=await response.json();
      image.classList.toggle('rotate180',mode==='raw'&&currentStatus.rotation===180);
      if(!changingDirection)node('live-rotation').value=String(currentStatus.rotation||0);
      const parts=[];
      if(Number.isFinite(currentStatus.source_age_ms))parts.push('最新视频帧到达 '+(currentStatus.source_age_ms/1000).toFixed(2)+' 秒前');
      if(mode==='detection'&&Number.isFinite(currentStatus.detection_ms))parts.push('推理 '+Math.round(currentStatus.detection_ms)+' ms');
      node('live-metrics').textContent=parts.join(' · ');
      if(!wanted())return;
      if(!currentStatus.available){badge('正在等待新帧');if(!active)placeholder.textContent=currentStatus.message||'视频暂时不可用';}
      else show();
    }catch(error){if(wanted())badge(active?'视频连接保持 · 状态查询稍后重试':'正在连接');}
    finally{clearTimeout(deadline);statusBusy=false;}
  }
  update();setInterval(update,1000);
})();
