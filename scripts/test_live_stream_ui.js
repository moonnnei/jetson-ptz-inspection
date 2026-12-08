'use strict';
// Exercise the real stream reader/lifecycle with deterministic transport stalls.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(__dirname,'../src/inspection_console');
const script=fs.readFileSync(path.join(root,'live.js'),'utf8');
let groups=0;
const packet=(sequence=1)=>new Uint8Array(Buffer.concat([
  Buffer.from('--jetson-live\r\nContent-Type: image/jpeg\r\nContent-Length: 8\r\nX-Source-Sequence: '+sequence+'\r\n\r\n'),
  Buffer.from([255,216,1,2,3,4,255,217]),Buffer.from('\r\n')]));
async function boot(){
  const nodes=new Map(),timers=new Map(),requests=[],handlers=new Map(),streams=[],revoked=[];
  let id=0,clock=10000,urlId=0;
  const state={enabled:true,available:true,rotation:180,source_age_ms:40,detection_ms:300};
  function node(name){
    if(!nodes.has(name))nodes.set(name,{hidden:false,open:true,textContent:'',attrs:{},events:new Map(),
      classList:{values:new Set(),toggle(k,on){if(on)this.values.add(k);else this.values.delete(k);}},
      addEventListener(k,f){this.events.set(k,f);},removeAttribute(k){delete this[k];delete this.attrs[k];},
      setAttribute(k,v){this.attrs[k]=v;},requestFullscreen:async()=>{}});
    return nodes.get(name);
  }
  const document={hidden:false,fullscreenElement:null,getElementById:node,
    addEventListener:(k,f)=>handlers.set(k,f),exitFullscreen:async()=>{}};
  const window={addEventListener:(k,f)=>handlers.set(k,f)};
  const controls=[];
  const context=vm.createContext({document,window,console,AbortController,Blob,Uint8Array,TextDecoder,
    URL:{createObjectURL:()=> 'blob:frame-'+(++urlId),revokeObjectURL:v=>revoked.push(v)},state:{revision:0},
    request:async(url,payload)=>{controls.push({url,payload});state.rotation=payload.rotation;return {...payload};},
    Date:{now:()=>clock},setTimeout:(f,ms)=>{timers.set(++id,{f,ms});return id;},
    clearTimeout:key=>timers.delete(key),setInterval:f=>{handlers.set('interval',f);},
    fetch:async(url,options)=>{
      requests.push({url,options});
      if(url==='/api/live/status')return {ok:true,json:async()=>({...state})};
      assert.ok(url.startsWith('/live.mjpg?'));
      let waiting=null,queued=[],closed=false;
      const reader={
        read:()=>queued.length?Promise.resolve(queued.shift()):closed?Promise.resolve({done:true}):new Promise(resolve=>{waiting=resolve;}),
        cancel:async()=>{closed=true;if(waiting){waiting({done:true});waiting=null;}},
        push:value=>{const part=value===null?{done:true}:{done:false,value};if(waiting){const resolve=waiting;waiting=null;resolve(part);}else queued.push(part);}
      };
      options.signal.addEventListener('abort',()=>reader.cancel());streams.push(reader);
      return {ok:true,status:200,headers:{get:()=> 'multipart/x-mixed-replace; boundary=jetson-live'},body:{getReader:()=>reader}};
    }});
  vm.runInContext(script,context);
  const tick=async()=>{for(let i=0;i<25;i++)await Promise.resolve();};
  await tick();
  return {node,state,document,requests,controls,timers,handlers,streams,revoked,tick,window,context,
    advance:ms=>{clock+=ms;},fire:(name,event)=>node(name).events.get(event)(),
    frame:async(sequence=1)=>{streams.at(-1).push(packet(sequence));await tick();node('live-image').events.get('load')();await tick();}};
}
async function check(label,fn){await fn();groups++;}
(async()=>{
  await check('raw stream waits for a decoded frame before allowing click control',async()=>{
    const b=await boot();assert.equal(b.window.LiveView.ready(),false);
    assert.equal(b.streams.length,1);await b.frame();
    assert.ok(b.node('live-image').src.startsWith('blob:'));
    assert.equal(b.window.LiveView.ready(),true);
    assert.ok(b.node('live-image').classList.values.has('rotate180'));
    assert.deepEqual(b.controls,[]);assert.ok(b.requests.every(r=>!r.options.method));
  });
  await check('multipart bytes can split at every boundary and superseded frames are skipped',async()=>{
    const b=await boot();vm.runInContext('var parser=new LiveMultipartReader();',b.context);
    let frame=null;
    for(const byte of packet(42)){b.context.chunk=new Uint8Array([byte]);const result=vm.runInContext('parser.push(chunk)',b.context);if(result)frame=result;}
    assert.equal(frame.sequence,42);assert.equal(frame.jpeg.length,8);
    b.context.chunk=new Uint8Array(Buffer.concat([packet(43),packet(44)]));
    assert.equal(vm.runInContext('parser.push(chunk).sequence',b.context),44);
    b.context.chunk=new TextEncoder().encode('--x\r\nContent-Type: image/jpeg\r\nContent-Length: 2097153\r\n\r\n');
    assert.throws(()=>vm.runInContext('parser.push(chunk)',b.context),/length/);
  });
  await check('clean stream EOF keeps the last image and reconnects automatically',async()=>{
    const b=await boot();await b.frame();const src=b.node('live-image').src;
    b.streams[0].push(null);await b.tick();
    assert.equal(b.node('live-image').src,src);assert.equal(b.node('live-image').hidden,false);
    assert.equal(b.window.LiveView.ready(),false);
    b.advance(1200);b.handlers.get('interval')();await b.tick();assert.equal(b.streams.length,2);
    assert.equal(b.node('live-image').src,src);await b.frame(2);
    assert.equal(b.window.LiveView.ready(),true);assert.ok(b.revoked.includes(src));
  });
  await check('a silent connection stall is bounded and never turns the last image black',async()=>{
    const b=await boot();await b.frame();const src=b.node('live-image').src;
    b.advance(3100);b.handlers.get('interval')();await b.tick();
    assert.equal(b.node('live-image').src,src);assert.equal(b.node('live-image').hidden,false);
    assert.equal(b.window.LiveView.ready(),false);assert.match(b.node('live-badge').textContent,/重连/);
    b.advance(1200);b.handlers.get('interval')();await b.tick();await b.frame(2);
    assert.equal(b.window.LiveView.ready(),true);
  });
  await check('a fresh backend status alone cannot make an old displayed image clickable',async()=>{
    const b=await boot();await b.frame();b.advance(1600);b.handlers.get('interval')();await b.tick();
    assert.equal(b.window.LiveView.ready(),false);
    await b.frame(2);assert.equal(b.window.LiveView.ready(),true);
  });
  await check('detection polling is serialized after image load and not double rotated',async()=>{
    const b=await boot();b.fire('live-detection','click');await b.tick();
    assert.ok(b.node('live-image').src.startsWith('/live/detection.jpg?'));
    assert.ok(!b.node('live-image').classList.values.has('rotate180'));
    assert.equal([...b.timers.values()].filter(t=>t.ms===300).length,0);
    b.fire('live-image','load');assert.equal([...b.timers.values()].filter(t=>t.ms===300).length,1);
    assert.equal(b.window.LiveView.ready(),false);
  });
  await check('pause releases transport/object URLs and resume opens one fresh stream',async()=>{
    const b=await boot();await b.frame();const src=b.node('live-image').src;b.fire('live-pause','click');await b.tick();
    assert.equal(b.node('live-image').src,undefined);assert.equal(b.node('live-image').hidden,true);assert.ok(b.revoked.includes(src));
    b.fire('live-pause','click');await b.tick();assert.equal(b.streams.length,2);await b.frame(2);
  });
  await check('rotation updates the open stream without double flipping or reconnecting',async()=>{
    const b=await boot();await b.frame();const src=b.node('live-image').src;
    b.node('live-rotation').value='0';await b.fire('live-rotation','change');await b.tick();
    assert.equal(b.controls.length,1);assert.equal(b.controls[0].url,'/api/camera/orientation');
    assert.equal(b.controls[0].payload.rotation,0);assert.equal(b.node('live-image').src,src);
    assert.ok(!b.node('live-image').classList.values.has('rotate180'));assert.equal(b.streams.length,1);
  });
  await check('collapsed and hidden pages release the stream and suppress late frames',async()=>{
    const b=await boot();await b.frame();b.node('live-card').open=false;b.fire('live-card','toggle');await b.tick();
    assert.equal(b.node('live-image').src,undefined);
    b.node('live-card').open=true;b.fire('live-card','toggle');await b.tick();assert.equal(b.streams.length,2);await b.frame(2);
    b.document.hidden=true;b.handlers.get('visibilitychange')();await b.tick();assert.equal(b.node('live-image').src,undefined);
    b.document.hidden=false;b.handlers.get('visibilitychange')();await b.tick();assert.equal(b.streams.length,3);
  });
  await check('corrupt image retries while retaining the last successfully decoded frame',async()=>{
    const b=await boot();await b.frame();const src=b.node('live-image').src;
    b.streams[0].push(packet(2));await b.tick();b.fire('live-image','error');await b.tick();
    assert.equal(b.node('live-image').src,src);assert.equal(b.node('live-image').hidden,false);
    b.advance(1200);b.handlers.get('interval')();await b.tick();assert.equal(b.streams.length,2);
  });
  await check('transient status failures do not close a healthy active stream',async()=>{
    const b=await boot();await b.frame();const src=b.node('live-image').src;
    b.state.available=false;b.handlers.get('interval')();await b.tick();
    assert.equal(b.node('live-image').src,src);assert.equal(b.node('live-image').hidden,false);
    b.state.available=true;b.handlers.get('interval')();await b.tick();assert.equal(b.streams.length,1);
  });
  await check('unload releases the stream without reconnecting',async()=>{
    const b=await boot();await b.frame();b.handlers.get('pagehide')();b.handlers.get('interval')();await b.tick();
    assert.equal(b.node('live-image').src,undefined);assert.equal(b.streams.length,1);
  });
  await check('all referenced elements exist and the CSP explicitly permits local frame blobs',async()=>{
    const html=fs.readFileSync(path.join(root,'index.html'),'utf8');
    const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);assert.equal(ids.length,new Set(ids).size);
    for(const match of script.matchAll(/node\('([^']+)'\)/g))assert.ok(ids.includes(match[1]),match[1]);
    assert.ok(html.includes('src="/live.js" defer'));
    assert.match(fs.readFileSync(path.join(root,'server.py'),'utf8'),/img-src 'self' data: blob:/);
  });
  console.log('Live stream/lifecycle checks passed: '+groups+' groups; no browser rendering claimed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
