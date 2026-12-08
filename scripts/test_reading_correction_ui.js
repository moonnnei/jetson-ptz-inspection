'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const nodes=new Map();let setup;const calls=[];
class Node{
  constructor(tag){this.tag=tag;this.children=[];this.handlers={};this.textContent='';this._value='';}
  set id(value){this._id=value;nodes.set(value,this);}get id(){return this._id;}
  set value(value){this._value=String(value);}get value(){return this._value;}
  append(...items){this.children.push(...items);}before(){}
  addEventListener(name,fn){this.handlers[name]=fn;}setAttribute(){}
  showModal(){this.open=true;}close(){this.open=false;}
  click(){return this.handlers.click?.();}
}
const current=new Node('section');current.id='results-current';
const s={revision:1,capabilities:{reading:true},reading_runtime:{enabled:true},schedule:{enabled:false},runtime:{active_job:null},manual_control:{active:false},automatic_registration:{active:false},scene_initialization:{active:false}};
const result={capture_id:'photo-1',status:'captured',reading:10,reading_status:'estimated',reading_detail:{unit:'V',degradation:{original_reason:'pointer_outside_calibrated_range'}}};
const row={name:'电压表',photo:{nativeCrop:true,source:'same-photo.jpg'},sourceResult:result,sourceJobId:'round-1',asset:{}};
const ctx={console,window:{},document:{body:new Node('body'),createElement:tag=>new Node(tag),createTextNode:text=>({textContent:text}),getElementById:id=>nodes.get(id),addEventListener:(name,fn)=>{setup=fn;}},toast(){},
 request:async(path,body)=>{calls.push({path,body});if(!body)return s;
  if(body.reset)result.reading_correction=null;else result.reading_correction={value:body.value,unit:body.unit,phase_direction:body.phase_direction,recorded_at:'2026-10-28T00:00:00Z'};
  return {revision:++s.revision};},load:async()=>ctx.window.MeterReadings.update(s)};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(require.resolve('../src/inspection_console/reading_ui.js'),'utf8'),ctx);setup();ctx.window.MeterReadings.update(s);
const M=ctx.window.MeterReadings;
const correct=()=>M.card(row,false).children.find(n=>n.textContent==='修正');
const form=()=>nodes.get('reading-correction-value')&&nodes.get('reading-correction-dialog').children.find(n=>n.tag==='form');
(async()=>{
 assert.equal(M.text(result),'10 V');assert.equal(correct().disabled,false);
 correct().click();assert(nodes.get('reading-correction-dialog').open);
 assert.match(nodes.get('reading-correction-source').textContent,/降级估算/);
 assert.equal(nodes.get('reading-correction-image').src,'/images/same-photo.jpg');
 nodes.get('reading-correction-value').value='0';
 await form().handlers.submit({preventDefault(){}});
 const post=calls.find(c=>c.path==='/api/reading/correct');assert.equal(post.body.value,0);assert.equal(post.body.capture_id,'photo-1');assert.equal(post.body.job_id,'round-1');
 assert.equal(result.reading,10);assert.equal(M.text(result),'0 V');assert(!nodes.get('reading-correction-dialog').open);
 correct().click();await nodes.get('reading-correction-reset').click();assert.equal(M.text(result),'10 V');
 correct().click();nodes.get('reading-correction-value').value='';const count=calls.length;
 await form().handlers.submit({preventDefault(){}});assert.equal(calls.length,count);
 Object.assign(result,{reading:.9,reading_detail:{unit:'cos φ',gauge_kind:'power_factor',phase_direction:'leading'}});
 assert.equal(M.text(result),'0.9 cos φ（超前）');
 correct().click();assert.equal(nodes.get('reading-correction-direction').value,'leading');
 nodes.get('reading-correction-direction').value='lagging';
 await form().handlers.submit({preventDefault(){}});
 assert.equal(calls.at(-1).body.phase_direction,'lagging');assert.equal(M.text(result),'0.9 cos φ（滞后）');
 s.runtime.active_job='running';M.update(s);assert(correct().disabled);
 assert.equal(M.text({reading_status:'unreadable',reading_estimate:{value:0,unit:'A'}}),'0 A');
 console.log('Reading correction UI passed: plain values, source in dialog, same-photo binding, zero, save/reset, invalid input and busy gate.');
})().catch(e=>{console.error(e);process.exitCode=1;});
