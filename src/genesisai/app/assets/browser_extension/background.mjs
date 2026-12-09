import {BrowserEngine, BrowserFailure} from './engine.mjs';
import {ReceiptCache} from './receipts.mjs';

const HOST = 'com.genesisai.browser';
const browserId = 'browser_' + crypto.randomUUID().replaceAll('-', '');
let port = null, connected = false, connectionIssue = '', sessions = [];
const pendingUi = new Map(), receipts = new ReceiptCache();
const adapter = {
  attach: tabId => chrome.debugger.attach({tabId}, '1.3'),
  detach: tabId => chrome.debugger.detach({tabId}),
  send: (tabId, method, params) => chrome.debugger.sendCommand({tabId}, method, params),
};
const engine = new BrowserEngine(adapter, browserId, (tabId, reason) => {
  if (connected) port.postMessage({type:'event',event:'revoked',tab_id:tabId,reason});
});
function disconnect(reason) {
  connected = false; connectionIssue = reason || '本机连接已断开'; sessions = [];
  for (const request of pendingUi.values()) { clearTimeout(request.timer); request.reject(new Error(connectionIssue)); }
  pendingUi.clear();
  for (const tabId of Array.from(engine.tabs.keys())) void engine.detach(tabId, '本机连接断开，授权已撤销');
}
function sendUi(operation, fields = {}) {
  if (!connected) return Promise.reject(new Error('请先连接本机 GenesisAI 服务'));
  const id = crypto.randomUUID();
  return new Promise((resolve,reject) => {
    const timer = setTimeout(() => { pendingUi.delete(id); reject(new Error('本机服务未返回授权回执')); },5000);
    pendingUi.set(id,{resolve,reject,timer});
    port.postMessage({type:'ui_request',id,operation,...fields});
  });
}
async function handleCommand(message) {
  if (typeof message.id !== 'string' || message.id.length > 100) throw new BrowserFailure('browser_protocol','命令编号无效');
  return receipts.run(message, async () => {
    try { return {type:'result',id:message.id,ok:true,data:await engine.command(message)}; }
    catch (error) { return {type:'result',id:message.id,ok:false,error:{code:error.code || 'browser_cdp_error',message:String(error.message || '浏览器操作失败').slice(0,400),executed:error.executed ?? false}}; }
  });
}
async function nativeMessage(message, currentPort) {
  if (currentPort !== port) return;
  if (message.type === 'hello_ack') {
    if (message.protocol !== 1) { disconnect('桥接协议版本不匹配'); currentPort.disconnect(); return; }
    connected = true; connectionIssue = ''; sessions = message.sessions || [];
  } else if (message.type === 'ui_result') {
    const request = pendingUi.get(message.id); if (!request) return;
    pendingUi.delete(message.id); clearTimeout(request.timer);
    if (message.ok) request.resolve(message.data); else request.reject(new Error(message.error?.message || '授权被拒绝'));
  } else if (message.type === 'command') {
    const result = await handleCommand(message);
    if (connected && currentPort === port) currentPort.postMessage(result);
  } else if (message.type === 'revoke') {
    const state = engine.tabs.get(message.tab_id);
    if (state?.grant_id === message.grant_id) await engine.detach(message.tab_id,message.reason || '任务已结束');
  } else if (message.type === 'connection_error') { disconnect(message.code); currentPort.disconnect(); }
}
async function connect() {
  if (connected) return;
  if (port) { try { port.disconnect(); } catch {} }
  receipts.clear();
  const current = chrome.runtime.connectNative(HOST); port = current;
  current.onMessage.addListener(message => { void nativeMessage(message,current).catch(() => disconnect('桥接消息无效，已解除控制')); });
  current.onDisconnect.addListener(() => {
    const issue = chrome.runtime.lastError?.message;
    if (current === port) { port = null; disconnect(issue || '本机连接已断开'); }
  });
  current.postMessage({type:'hello',protocol:1,browser_id:browserId,browser_version:navigator.userAgent});
  const deadline = Date.now()+5000;
  while (!connected && port === current && Date.now()<deadline) await new Promise(resolve => setTimeout(resolve,50));
  if (!connected) { current.disconnect(); throw new Error(connectionIssue || '连接未完成，请检查原生宿主注册和本机服务'); }
}
async function popup(message, sender) {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('popup.html')) throw new Error('仅允许扩展自己的授权界面');
  if (message.action === 'connect') await connect();
  if (message.action === 'refresh' && connected) sessions = (await sendUi('sessions')).sessions;
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  if (message.action === 'grant') {
    if (!connected || !Number.isInteger(tab?.id)) throw new Error('请先连接本机服务并打开目标网页');
    const session = sessions.find(item => item.session_id === message.session_id && item.run_id === message.run_id);
    if (!session) throw new Error('请选择当前有效任务');
    const grantId = crypto.randomUUID();
    await engine.attach(tab, session, grantId);
    try { await sendUi('grant',{tab_id:tab.id,url:tab.url,title:tab.title || '',grant_id:grantId,...session}); }
    catch(error) { await engine.detach(tab.id,'授权未被本机服务确认'); throw error; }
  }
  if (message.action === 'revoke' && Number.isInteger(tab?.id)) await engine.detach(tab.id,'用户解除当前标签页控制');
  if (message.action === 'stop') for (const id of Array.from(engine.tabs.keys())) await engine.detach(id,'用户停止所有浏览器操作');
  return {connected,connection_issue:connectionIssue,browser_id:browserId,extension_id:chrome.runtime.id,sessions,
    current_tab:tab ? {id:tab.id,title:tab.title || '',url:tab.url || '',authorized:engine.tabs.has(tab.id)} : null,
    authorized_tabs:Array.from(engine.tabs.values()).map(item => ({tab_id:item.tabId,title:item.title,origin:item.origin,session_id:item.session_id,run_id:item.run_id}))};
}
chrome.runtime.onMessage.addListener((message,sender,reply) => {
  popup(message,sender).then(data => reply({ok:true,data}), error => reply({ok:false,error:String(error.message || error)}));
  return true;
});
chrome.debugger.onEvent.addListener((target,method,params) => { if (target.tabId !== undefined) engine.event(target.tabId,method,params); });
chrome.debugger.onDetach.addListener((target,reason) => { if (target.tabId !== undefined) engine.detached(target.tabId,reason); });
chrome.tabs.onRemoved.addListener(tabId => engine.detached(tabId,'标签页已关闭'));
