'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const root = path.resolve(__dirname, '../..');
const ui = require(path.join(root, 'src/device_setup/app.js'));
const config = {camera_host:'192.168.0.64',http_port:'80',rtsp_port:'1554',rtsp_path:'/Streaming/channels/101',camera_user:'admin'};
assert.deepStrictEqual(ui.configuration(config), {...config,http_port:80,rtsp_port:1554});
for (const invalid of ['0','65536','1.5','80x','',NaN]) assert.throws(()=>ui.parsePort(invalid));
for (const host of ['http://example.com','admin:secret@example.com','camera/path','camera\nname','camera?x']) assert.throws(()=>ui.configuration({...config,camera_host:host}));
assert.throws(()=>ui.configuration({...config,rtsp_path:'rtsp://name/live'}));
assert.throws(()=>ui.configuration({...config,camera_user:''}));
assert.strictEqual(ui.workbenchURL('192.168.0.4',8775),'http://192.168.0.4:8775/');
assert.strictEqual(ui.workbenchURL('tx2.local',8775),'http://tx2.local:8775/');
assert.strictEqual(ui.workbenchURL('2001:db8::1',8775),'http://[2001:db8::1]:8775/');
assert.throws(()=>ui.workbenchURL('evil.invalid/path',8775));
const state={services:{console:{status:'stopped'},preview:{status:'stopped'}},operation:{active:false}};
assert.strictEqual(ui.controls(state,false,false,true).start,true);
assert.strictEqual(ui.controls(state,true,false,true).start,false,'unsaved edits must block launch');
assert.strictEqual(ui.controls(state,false,true,true).start,false,'pending request must block duplicate launch');
assert.strictEqual(ui.controls(state,false,false,false).start,false,'disconnected UI must not launch');
const running={...state,services:{console:{status:'running'},preview:{status:'stopped'}}};
assert.strictEqual(ui.controls(running,false,false,true).save,false,'running camera consumer prevents config replacement');
assert.strictEqual(ui.controls(running,false,false,true).consoleStop,true);
assert.strictEqual(ui.controls(running,false,false,true).previewStart,true);
const external={...state,services:{console:{status:'external'},preview:{status:'stopped'}}};
assert.strictEqual(ui.controls(external,false,false,true).consoleStart,false,'do not claim occupied legacy instance');
assert.strictEqual(ui.controls(external,false,false,true).consoleStop,false,'only owned processes can stop');
assert.strictEqual(ui.controls(external,false,false,true).start,false,'launch-all cannot take over external services');
const unconfirmed={...state,services:{console:{status:'stop_unconfirmed'},preview:{status:'stopped'}}};
assert.strictEqual(ui.controls(unconfirmed,false,false,true).consoleStop,true,'owned unconfirmed stop permits retry');
assert.strictEqual(ui.controls(unconfirmed,false,false,true).consoleStart,false,'no replacement before stopped');
assert.strictEqual(ui.controls(unconfirmed,false,false,true).save,false,'unconfirmed stop locks camera configuration');
assert.strictEqual(ui.controls(unconfirmed,false,false,true).start,false,'launch-all waits for stop confirmation');
assert.strictEqual(ui.controls({...state,operation:{active:true}},false,false,true).check,false);
const html=fs.readFileSync(path.join(root,'src/device_setup/index.html'),'utf8');
const js=fs.readFileSync(path.join(root,'src/device_setup/app.js'),'utf8');
assert(html.includes('type="password"'));
assert(!/on(click|load|submit)=|<script[^>]*>\s*[^<\s]/i.test(html),'no inline script or handlers');
assert(!/https?:\/\//.test((html.match(/<(script|link)[^>]+>/g)||[]).join('')),'all assets must be local');
assert(!/innerHTML|localStorage|sessionStorage|eval\(/.test(js),'credentials and remote labels must not enter browser storage or HTML evaluation');
for(const id of ['save-config','check-camera','start-all','start-preview','stop-preview','start-console','stop-console','open-console','camera-password','network-addresses'])assert(html.includes('id="'+id+'"'),id);
async function browserBehavior() {
  const vm=require('vm');
  class Element {
    constructor(){this.value='';this.children=[];this.listeners={};this.attrs={};this.disabled=false;this.textContent='';}
    get firstChild(){return this.children[0]||null;}
    appendChild(child){this.children.push(child);}
    removeChild(child){this.children.splice(this.children.indexOf(child),1);}
    setAttribute(name,value){this.attrs[name]=value;}
    removeAttribute(name){delete this.attrs[name];if(name==='href')delete this.href;}
    addEventListener(name,fn){this.listeners[name]=fn;}
    trigger(name){this.listeners[name]({preventDefault(){}});}
  }
  const elements={};
  for(const match of html.matchAll(/\bid="([^"]+)"/g))elements[match[1]]=new Element();
  const doc={getElementById(id){assert(elements[id],id);return elements[id];},createElement(){return new Element();}};
  let serverState={config:ui.configuration(config),services:{console:{status:'stopped'},preview:{status:'stopped'}},network:{addresses:['192.168.0.4','<img src=x>'],console_port:8775},operation:{active:false},csrf_token:'test-csrf',password_available:false};
  const requests=[];
  const timers=new Map();let timerID=0;
  const browser={document:doc,location:{hostname:'192.168.0.4'},fetch:async function(url,options){
    const body=options.body?JSON.parse(options.body):null;
    requests.push({url,method:options.method,body,headers:options.headers});
    if(url==='/api/config')serverState.config={...body};
    if(url==='/api/check'){serverState.operation={active:true,kind:'check',message:'正在检查连接'};serverState.password_available=true;}
    return {ok:true,json:async()=>JSON.parse(JSON.stringify(url==='/api/state'?serverState:{accepted:true}))};
  }};
  vm.runInNewContext(js,{window:browser,AbortController,console,setTimeout(fn){const id=++timerID;timers.set(id,fn);return id;},clearTimeout(id){timers.delete(id);}});
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  const nextPoll=async()=>{const item=[...timers.entries()].find(([,fn])=>fn.name==='poll');assert(item,'poll scheduled');timers.delete(item[0]);item[1]();await settle();};
  await settle();
  assert.strictEqual(requests.filter(r=>r.method==='POST').length,0,'opening page never starts hardware');
  assert.strictEqual(elements['camera-host'].value,'192.168.0.64');
  assert.strictEqual(elements['network-addresses'].children[1].textContent,'<img src=x>','remote labels remain text');
  elements['camera-host'].value='192.168.2.64';elements['camera-form'].trigger('input');
  serverState.config.camera_host='192.168.3.64';await nextPoll();
  assert.strictEqual(elements['camera-host'].value,'192.168.2.64','background state must preserve user edits');
  assert.strictEqual(elements['start-all'].disabled,true,'cannot start using unsaved UI configuration');
  elements['camera-password'].value='example-private-password';
  elements['camera-form'].trigger('submit');await settle();
  const save=requests.find(r=>r.url==='/api/config');
  assert(!('password' in save.body),'configuration persistence excludes password');
  assert.strictEqual(elements['camera-password'].value,'example-private-password','saving does not consume password');
  elements['check-camera'].trigger('click');
  assert.strictEqual(elements['camera-password'].value,'','password cleared immediately on transfer');
  await settle();
  const check=requests.find(r=>r.url==='/api/check');
  assert.strictEqual(check.headers['X-CSRF-Token'],'test-csrf');
  assert.strictEqual(check.body.password,'example-private-password');
  assert.strictEqual(elements['start-all'].disabled,true,'active check blocks competing actions');
  serverState.operation={active:false,status:'failed',error:'camera_auth_failed',message:'相机认证失败'};
  await nextPoll();
  assert.strictEqual(elements.notice.textContent,'相机认证失败','terminal failure remains visible');
  assert.strictEqual(elements['start-all'].disabled,false,'page recovers without reload');
  serverState.services.console={status:'running'};await nextPoll();
  assert.strictEqual(elements['open-console'].href,'http://192.168.0.4:8775/');
}
browserBehavior().then(()=>console.log('Device setup UI: pure helpers and real-script DOM flow checks passed.')).catch(error=>{console.error(error);process.exitCode=1;});
