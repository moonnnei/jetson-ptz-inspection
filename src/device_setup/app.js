(function (root) {
  'use strict';
  var FIELD_IDS = {camera_host:'camera-host', http_port:'http-port', rtsp_port:'rtsp-port', rtsp_path:'rtsp-path', camera_user:'camera-user'};
  var STATUS = {running:['运行中','good'], stopped:['未启动','neutral'], starting:['正在启动','warn'], stopping:['正在停止','warn'], stop_unconfirmed:['停止尚未确认','bad'], external:['已有外部实例','warn'], occupied:['端口已占用','warn'], in_use:['已有外部实例','warn'], failed:['启动失败','bad'], error:['异常','bad'], exited:['已退出','neutral'], unknown:['状态未知','neutral']};
  function parsePort(value) {
    var text = String(value).trim();
    if (!/^\d+$/.test(text) || Number(text) < 1 || Number(text) > 65535) throw new Error('端口必须为 1～65535 的整数。');
    return Number(text);
  }
  function configuration(values) {
    var host = String(values.camera_host || '').trim();
    if (!host || host.length > 253 || /[\s/@?#\\]/.test(host) || host.indexOf('://') >= 0) throw new Error('请填写相机 IP 或主机名，不包含协议、路径或账号密码。');
    var path = String(values.rtsp_path || '').trim();
    if (!path || path.charAt(0) !== '/' || path.length > 256 || /[\s#\\]/.test(path) || path.indexOf('://') >= 0) throw new Error('视频流路径应以 / 开头，且不包含空格、协议或账号密码。');
    var user = String(values.camera_user || '').trim();
    if (!user || user.length > 64 || /[\r\n\x00]/.test(user)) throw new Error('请填写有效的相机用户名。');
    return {camera_host:host,http_port:parsePort(values.http_port),rtsp_port:parsePort(values.rtsp_port),rtsp_path:path,camera_user:user};
  }
  function workbenchURL(hostname, port) {
    var host = String(hostname || '');
    if (!host || /[\s/@?#\\]/.test(host)) throw new Error('当前访问地址无效。');
    if (host.indexOf(':') >= 0 && host.charAt(0) !== '[') host = '[' + host + ']';
    return 'http://' + host + ':' + parsePort(port || 8775) + '/';
  }
  function serviceState(service) {
    var status = service && service.status || 'unknown';
    var label = STATUS[status] || [String(status), 'neutral'];
    return {status:status,label:label[0],tone:label[1],running:status==='running',busy:status==='starting'||status==='stopping'||status==='stop_unconfirmed',retryStop:status==='stop_unconfirmed',external:status==='external'||status==='occupied'||status==='in_use'};
  }
  function controls(state, dirty, pending, connected) {
    var available = !!state && !!connected;
    var busy = !!pending || !!(state && state.operation && state.operation.active);
    var consoleState = serviceState(state && state.services && state.services.console);
    var previewState = serviceState(state && state.services && state.services.preview);
    var locked = consoleState.running || previewState.running || consoleState.busy || previewState.busy || consoleState.external || previewState.external;
    return {busy:busy,save:available&&!busy&&!locked,check:available&&!busy&&!dirty,start:available&&!busy&&!dirty&&!consoleState.busy&&!previewState.busy&&!consoleState.external&&!previewState.external,
      consoleStart:available&&!busy&&!dirty&&!consoleState.running&&!consoleState.busy&&!consoleState.external,
      previewStart:available&&!busy&&!dirty&&!previewState.running&&!previewState.busy&&!previewState.external,
      consoleStop:available&&!busy&&(consoleState.running||consoleState.retryStop),previewStop:available&&!busy&&(previewState.running||previewState.retryStop),
      open:available&&(consoleState.running||consoleState.external),fields:available&&!busy&&!locked};
  }
  var exported = {configuration:configuration,parsePort:parsePort,workbenchURL:workbenchURL,serviceState:serviceState,controls:controls};
  if (typeof module !== 'undefined' && module.exports) module.exports = exported;
  if (!root.document) return;
  var document = root.document, state = null, dirty = false, pending = false, connected = false, initialized = false, lastOperation = '';
  function el(id) {return document.getElementById(id);}
  function notice(message,tone) {el('notice').textContent=message;el('notice').className='notice '+(tone||'neutral');}
  function readForm() {var data={};Object.keys(FIELD_IDS).forEach(function(key){data[key]=el(FIELD_IDS[key]).value;});return configuration(data);}
  function fillForm(config) {Object.keys(FIELD_IDS).forEach(function(key){el(FIELD_IDS[key]).value=config[key]===undefined?'':config[key];});initialized=true;}
  function render() {
    var flags=controls(state,dirty,pending,connected);
    el('connection-status').textContent=connected?'管理服务在线':'管理服务连接中断';
    el('connection-status').className='badge '+(connected?'good':'bad');
    Object.keys(FIELD_IDS).forEach(function(key){el(FIELD_IDS[key]).disabled=!flags.fields;});
    el('save-config').disabled=!flags.save;
    el('check-camera').disabled=!flags.check;
    el('start-all').disabled=!flags.start || !!(state && serviceState(state.services.console).running && serviceState(state.services.preview).running);
    ['console','preview'].forEach(function(name){
      var service=serviceState(state&&state.services&&state.services[name]);
      el(name+'-status').textContent=service.label;el(name+'-status').className='badge '+service.tone;
      el('start-'+name).disabled=!flags[name+'Start'];el('stop-'+name).disabled=!flags[name+'Stop'];
    });
    el('config-status').textContent=dirty?'有未保存的修改':(initialized?'当前已保存':'等待配置');
    el('config-status').className='small '+(dirty?'':'muted');
    el('operation-indicator').textContent=flags.busy?'正在处理，请稍候':'状态自动更新';
    el('password-status').textContent=state&&state.password_available?'本次会话已有密码；输入新密码可替换。密码不会返回到网页或保存在配置文件中。':'密码仅在本次管理服务会话中保留，管理服务重启后需要重新输入。';
    var link=el('open-console');
    link.setAttribute('aria-disabled',String(!flags.open));
    if(flags.open) link.href=workbenchURL(root.location.hostname,state.network&&state.network.console_port||8775);
    else link.removeAttribute('href');
    var addresses=state&&state.network&&state.network.addresses||[];
    var list=el('network-addresses');
    while(list.firstChild) list.removeChild(list.firstChild);
    (addresses.length?addresses:['尚未获取网络地址']).forEach(function(address){var item=document.createElement('li');item.textContent=String(address);list.appendChild(item);});
  }
  async function request(path, body) {
    var controller=new AbortController(),timer=setTimeout(function(){controller.abort();},10000);
    try {
      var options={method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',signal:controller.signal,headers:{'Accept':'application/json'}};
      if(body!==undefined){options.headers['Content-Type']='application/json';options.headers['X-CSRF-Token']=state&&state.csrf_token||'';options.body=JSON.stringify(body);}
      var response=await root.fetch(path,options),data;
      try{data=await response.json();}catch(unused){throw new Error('服务没有返回有效状态，请稍后重试。');}
      if(!response.ok)throw new Error(data.message||data.error||'请求未完成。');
      return data;
    }catch(error){if(error.name==='AbortError')throw new Error('请求超时，操作可能仍在后台进行；请等待状态更新，避免重复启动。');throw error;}
    finally{clearTimeout(timer);}
  }
  function receive(next) {
    state=next;connected=true;
    if(!initialized){fillForm(next.config||{});notice('确认相机连接参数，保存后输入密码并检查连接。','neutral');}
    var op=next.operation||{},stamp=JSON.stringify([op.active,op.kind,op.status,op.error,op.message]);
    if(stamp!==lastOperation){
      lastOperation=stamp;
      if(op.active)notice(op.message||'正在执行'+(op.kind||'操作')+'，状态会自动更新。','neutral');
      else if(op.error)notice(op.message||op.error,'bad');
      else if(op.message)notice(op.message,'good');
    }
    if(next.config_error){dirty=true;notice('已保存的配置无法读取，请核对并重新保存连接参数。','warn');}
    render();
  }
  async function refresh() {
    try{receive(await request('/api/state'));return true;}
    catch(error){connected=false;notice('暂时无法连接管理服务，正在自动重试。'+error.message,'bad');render();return false;}
  }
  async function perform(path, body, successText) {
    if(pending)return;
    pending=true;render();notice('正在提交操作…','neutral');
    try{
      await request(path,body);
      if(path==='/api/config'){
        try{if(JSON.stringify(readForm())===JSON.stringify(body))dirty=false;}catch(unused){}
      }
      await refresh();
      if(connected && !(state.operation&&(state.operation.active||state.operation.error||state.operation.status==='failed')))notice(successText,'good');
    }catch(error){notice(error.message,'bad');}
    finally{pending=false;render();}
  }
  function withPassword(body) {
    var password=el('camera-password').value;
    if(!password && !(state&&state.password_available))throw new Error('请先输入相机密码。');
    if(password){body.password=password;el('camera-password').value='';}
    return body;
  }
  function authenticatedAction(path,target) {
    try{var body=target?{target:target}:{};perform(path,withPassword(body),path==='/api/check'?'连接检查已提交。':'启动请求已提交，服务状态将自动更新。');}
    catch(error){notice(error.message,'warn');}
  }
  el('camera-form').addEventListener('input',function(){dirty=true;render();});
  el('camera-form').addEventListener('submit',function(event){event.preventDefault();try{perform('/api/config',readForm(),'连接配置已保存。');}catch(error){notice(error.message,'warn');}});
  el('check-camera').addEventListener('click',function(){authenticatedAction('/api/check');});
  el('start-all').addEventListener('click',function(){authenticatedAction('/api/start','all');});
  ['console','preview'].forEach(function(name){
    el('start-'+name).addEventListener('click',function(){authenticatedAction('/api/start',name);});
    el('stop-'+name).addEventListener('click',function(){perform('/api/stop',{target:name},'停止请求已提交。');});
  });
  async function poll(){await refresh();setTimeout(poll,state&&state.operation&&state.operation.active?1000:2500);}
  poll();
})(typeof window!=='undefined'?window:globalThis);
