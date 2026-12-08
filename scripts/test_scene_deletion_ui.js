'use strict';
// Execute production handlers against DOM/HTTP contracts; no browser or hardware.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../src/inspection_console'),source=fs.readFileSync(path.join(root,'scene_delete.js'),'utf8');
const html=fs.readFileSync(path.join(root,'index.html'),'utf8'),ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
assert.equal(new Set(ids).size,ids.length);for(const m of source.matchAll(/\$\('([^']+)'\)/g))assert(ids.includes(m[1]),m[1]);
const nodes=new Map(ids.map(id=>[id,{disabled:false,hidden:false,checked:false,handlers:{},addEventListener(e,f){this.handlers[e]=f;},
  showModal(){this.open=true;},close(){this.open=false;this.handlers.close?.();},focus(){this.focused=true;}}]));
const calls=[],toasts=[];let bind,loads=0,invalidations=0,fail=false;
const s={revision:7,maps:[{id:'A'},{id:'B'}],schedule:{enabled:false},runtime:{active_job:null},manual_control:{active:false},
  scene_initialization:{active:false},automatic_registration:{active:false,queued:0}};
const ctx={console,state:s,mapId:'A',frameId:'frame',selectedId:'candidate',busy:false,window:{InspectionResults:{invalidateArchive(){invalidations++;}}},
  document:{addEventListener(e,f){if(e==='DOMContentLoaded')bind=f;}},$:id=>nodes.get(id),toast:(...x)=>toasts.push(x),
  async load(){loads++;ctx.mapId=s.maps.at(-1)?.id||null;},
  async request(url,body){
    calls.push({url,body});
    if(url.endsWith('preview'))return {revision:s.revision,map_id:body.map_id,title:'示例场景',fingerprint:'bound',
      counts:{frames:2,candidates:8,instruments:4,unique_jobs:3},schedule_binding_cleared:false};
    if(fail)throw Error('stale revision');
    s.maps=s.maps.filter(m=>m.id!==body.map_id);s.revision++;
    return {revision:s.revision,result:{archive_id:'deleted-scene-1234567890123456'}};
  }};
vm.createContext(ctx);vm.runInContext(source,ctx);bind();
const click=id=>nodes.get(id).handlers.click();const update=()=>ctx.window.SceneDeletion.update(s,ctx.mapId);
const submit=()=>nodes.get('scene-delete-form').handlers.submit({preventDefault(){}});
(async()=>{
  update();assert.equal(nodes.get('scene-delete').disabled,false);
  await click('scene-delete');assert.equal(nodes.get('scene-delete-dialog').open,true);assert.equal(nodes.get('scene-delete-agree').checked,false);
  assert(nodes.get('scene-delete-status').textContent.includes('不回收图片磁盘空间'));
  await submit();assert.equal(calls.filter(c=>c.url==='/api/maps/delete').length,0,'unchecked deletion cannot submit');
  nodes.get('scene-delete-agree').checked=true;update();assert.equal(nodes.get('scene-delete-confirm').disabled,false);
  s.revision++;update();assert.equal(nodes.get('scene-delete-confirm').disabled,true);await submit();
  assert.equal(calls.filter(c=>c.url==='/api/maps/delete').length,0,'stale previews cannot submit');
  click('scene-delete-cancel');await click('scene-delete');nodes.get('scene-delete-agree').checked=true;
  s.runtime.active_job='job';update();await submit();assert.equal(calls.filter(c=>c.url==='/api/maps/delete').length,0);
  s.runtime.active_job=null;update();await submit();
  const deletion=calls.find(c=>c.url==='/api/maps/delete');assert.equal(deletion.body.map_id,'A');assert.equal(deletion.body.confirm_map_id,'A');
  assert.equal(deletion.body.fingerprint,'bound');assert.equal(ctx.mapId,'B');assert.equal(loads,1);assert.equal(invalidations,1);
  assert.equal(nodes.get('scene-delete-dialog').open,false);assert.equal(nodes.get('scene-delete-backup').hidden,false);
  assert(nodes.get('scene-delete-backup').href.endsWith('deleted-scene-1234567890123456'));
  await click('scene-delete');nodes.get('scene-delete-agree').checked=true;fail=true;await submit();
  assert.deepEqual(s.maps,[{id:'B'}]);assert.equal(nodes.get('scene-delete-dialog').open,true);assert.equal(ctx.busy,false);
  assert(toasts.some(t=>String(t[0]).includes('stale revision')));assert.equal(calls.filter(c=>c.url==='/api/maps/delete').length,2,'failed delete is not automatically replayed');
  console.log('Scene deletion UI passed: explicit consent, stale preview, busy gate, bound target, no reload, backup link, cache reset, error recovery. No browser rendering claimed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
