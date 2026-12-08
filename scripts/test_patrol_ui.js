// Pure DOM-contract tests; these do not claim browser rendering or camera access.
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
const root=path.resolve(__dirname,'..');
const source=fs.readFileSync(path.join(root,'src/inspection_console/app.js'),'utf8');
const overview=fs.readFileSync(path.join(root,'src/inspection_console/overview.js'),'utf8');
const html=fs.readFileSync(path.join(root,'src/inspection_console/index.html'),'utf8');
const ids=new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]));
const dynamic=new Set([...source.matchAll(/\.id='([^']+)'/g)].map(m=>m[1]));
for(const m of (source+'\n'+overview).matchAll(/\$\('([^']+)'\)/g))
  assert(ids.has(m[1])||dynamic.has(m[1]),'Missing HTML target '+m[1]);
class Element {
  constructor(){this.children=[];this.listeners={};this.disabled=false;this.hidden=false;}
  replaceChildren(...nodes){this.children=nodes;}
  append(...nodes){this.children.push(...nodes);}
  closest(){return this;}
  addEventListener(type,fn){this.listeners[type]=fn;}
}
const nodes=new Map([...ids].map(id=>[id,new Element()]));
const state={schedule:{enabled:false,map_id:null,interval_seconds:300},
  instruments:[1,2,3,4].map(i=>({id:'M'+i,map_id:'scene',enabled:true,pose_status:'verified',visit_pose:{pan:i,tilt:0,zoom:2}})),
  runtime:{mode:'software_preset_capture',hardware_ready:true,active_job:null},
  capabilities:{automatic_registration:true},
  automatic_registration:{available:true,active:false,queued:0,paused:false,uncertain:0,duplicates:0,automatic_model_recheck:true}};
const calls=[];
const messages=[];
const context={busy:false,scheduleDraft:{mapId:null,dirty:false},window:{},toast:(...a)=>messages.push(a),state,mapId:'scene',$:id=>nodes.get(id),map:()=>({id:'scene',status:'review'}),
  el:(tag,text)=>({tag,text}),document:{body:{setAttribute(){},removeAttribute(){}},activeElement:null,querySelector:()=>new Element(),
    querySelectorAll:()=>[new Element(),new Element(),new Element(),new Element()]},
  act:(...args)=>calls.push(args)};
vm.createContext(context);
vm.runInContext(source.slice(source.indexOf('function scheduleSignature()'),source.indexOf('function renderHistory()')),context);
const render=()=>vm.runInContext('renderSchedule()',context);
render();assert.strictEqual(nodes.get('run-once').disabled,false);
assert.strictEqual(nodes.get('arm').disabled,true,'Unconfigured period must stay unavailable');
state.automatic_registration.active=true;render();assert(nodes.get('run-once').disabled);
state.automatic_registration.active=false;state.automatic_registration.queued=1;render();assert(nodes.get('run-once').disabled);
state.automatic_registration.paused=true;render();assert.strictEqual(nodes.get('annotation-resume').disabled,false);
state.automatic_registration.queued=0;state.schedule.enabled=true;render();assert(nodes.get('run-once').disabled);
assert(nodes.get('arm').disabled,'An enabled batch cannot be rearmed');
state.schedule.round_limit=5;state.schedule.completed_rounds=2;state.schedule.batch_id='batch-test';render();
assert(nodes.get('schedule-status').children.some(n=>n.text?.includes('2 / 5')));
state.schedule.enabled=false;state.schedule.state='batch_completed';render();
assert(nodes.get('schedule-status').children.some(n=>n.text?.includes('已自动停止')));
state.schedule.enabled=false;state.instruments[0].pose_status='unverified';render();assert(nodes.get('run-once').disabled);
const clickLine=source.split('\n').find(s=>s.includes("$('run-once').addEventListener('click'"));
vm.runInContext(clickLine,context);nodes.get('run-once').listeners.click();
assert.strictEqual(calls[0][0],'/api/patrol/run-once');
assert.strictEqual(calls[0][1].map_id,'scene');
assert(!calls.some(c=>c[0]==='/api/schedule/arm'),'One-shot must not arm periodic capture');
(async()=>{
  state.instruments[0].pose_status='verified';state.schedule.map_id='scene';state.revision=9;
  context.request=async(url,payload)=>{calls.push([url,payload]);if(url==='/api/state')return state;
    if(url==='/api/schedule/configure'){Object.assign(state.schedule,payload,{enabled:false});state.revision++;return {};}
    throw Error(url);};context.load=async()=>render();
  nodes.get('interval').value='12';vm.runInContext('markScheduleDraft()',context);
  nodes.get('round-mode').value='unlimited';vm.runInContext('markScheduleDraft()',context);
  render();assert.equal(nodes.get('interval').value,'12','polling after blur must preserve edits');
  assert(nodes.get('round-limit-field').hidden);
  const formLine=source.split('\n').find(s=>s.includes("$('schedule-form').addEventListener('submit'"));
  vm.runInContext(formLine,context);const submit=()=>nodes.get('schedule-form').listeners.submit({preventDefault(){}});
  await submit();let saved=calls.filter(c=>c[0]==='/api/schedule/configure').at(-1)[1];
  assert.equal(saved.interval_seconds,12);assert.equal(saved.round_limit,null);assert.equal(saved.revision,9);
  assert.equal(state.schedule.enabled,false,'saving must never arm motion');
  assert.equal(context.scheduleDraft.dirty,false);
  nodes.get('interval').value='0';nodes.get('round-mode').value='limited';nodes.get('round-limit').value='3';
  vm.runInContext('markScheduleDraft()',context);await submit();saved=calls.filter(c=>c[0]==='/api/schedule/configure').at(-1)[1];
  assert.equal(saved.interval_seconds,0);assert.equal(saved.round_limit,3);
  const count=calls.length;nodes.get('interval').value='-1';await submit();assert.equal(calls.length,count);
  nodes.get('interval').value='8';vm.runInContext('markScheduleDraft()',context);
  context.request=async(url)=>{if(url==='/api/state')return state;throw Error('保存失败');};
  await submit();render();assert.equal(nodes.get('interval').value,'8');assert(context.scheduleDraft.dirty);
  state.runtime.active_job='active';render();assert(nodes.get('schedule-save').disabled);state.runtime.active_job=null;
  context.mapId='new-scene';render();assert.equal(nodes.get('interval').value,String(state.schedule.interval_seconds));
  assert(!calls.some(c=>c[0]==='/api/schedule/arm'));
  console.log('Patrol UI passed: existing motion readiness, finite/infinite count, zero delay, dirty draft polling, fresh revision save, failed-save retention, scene switch and no auto-arm.');
})().catch(error=>{console.error(error);process.exitCode=1;});
