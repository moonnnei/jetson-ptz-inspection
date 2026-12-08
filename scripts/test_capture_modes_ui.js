'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const nodes=new Map(),handlers=new Map(),calls=[],focused=[];
function element(id){return {id,children:[],value:id==='capture-mode'?'daily':'',disabled:false,hidden:false,
  append(...v){this.children.push(...v);},replaceChildren(){this.children=[];},addEventListener(k,f){this[k]=f;}};}
function node(id){if(!nodes.has(id))nodes.set(id,element(id));return nodes.get(id);}
const state={runtime:{active_job:null,stop_pending:false},schedule:{enabled:false,capture_mode:'daily'},manual_control:{active:false},
  automatic_registration:{active:false,queued:0,paused:false,failed_items:[{queue_id:'q1',map_id:'map1',name:'电压表',instrument_id:'M1',candidate_id:'c1',reason:'failed',attempt_number:1}]},scene_initialization:{active:false}};
const context={window:{},document:{getElementById:node,activeElement:null,addEventListener:(k,f)=>handlers.set(k,f)},state,mapId:'map1',
  el:(tag,text)=>Object.assign(element(tag),{textContent:text}),button:(text,fn)=>Object.assign(element('button'),{textContent:text,click:fn}),
  act:async(path,payload)=>calls.push({path,payload}),Workbench:{focus:(...v)=>focused.push(v)}};
vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../src/inspection_console/capture_modes.js'),'utf8'),context);
const modes=context.window.CaptureModes;modes.update(state,'map1');
assert.equal(node('capture-mode').value,'daily');assert.equal(node('registration-retries').hidden,false);
const root=node('registration-retries'),row=root.children[2],text=row.children[0];
text.children.find(n=>n.textContent==='重新复检').click();
assert.equal(calls[0].path,'/api/annotations/retry');assert.equal(calls[0].payload.queue_ids[0],'q1');
text.children.find(n=>n.textContent==='在全景查看').click();assert.equal(focused[0][0],'c1');
state.runtime.active_job='busy';modes.update(state,'map1');
assert.equal(node('capture-mode').disabled,true);assert.equal(node('registration-retries').children[1].disabled,true);
state.runtime.active_job=null;state.automatic_registration.failed_items=[];modes.update(state,'map1');
assert.equal(node('registration-retries').hidden,true);
handlers.get('DOMContentLoaded')();node('capture-mode').value='demo';node('capture-mode').change();
assert.equal(modes.selected(),'demo');assert.match(node('capture-mode-note').textContent,/逐表/);
console.log('Capture mode and failed-item retry UI contracts passed (no hardware).');
