// 离线 CDP 替身用于边界测试，不代表已安装扩展或真实登录态验收。
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createHash, createPublicKey} from 'node:crypto';
import {runInNewContext} from 'node:vm';
import {BrowserEngine, BrowserFailure, diagnosticUrl, pageOrigin, pngSize} from '../src/genesisai/app/assets/browser_extension/engine.mjs';
import {ReceiptCache} from '../src/genesisai/app/assets/browser_extension/receipts.mjs';

const browser = 'browser_aaaaaaaaaaaaaaaa';
function fixture() {
  const sent = [], revoked = [];
  const engine = new BrowserEngine({send:async (id,method,params) => { sent.push({id,method,params}); return {result:{value:false}}; },
    attach:async()=>{}, detach:async()=>{}}, browser, (id,reason)=>revoked.push({id,reason}));
  const state = {tabId:7,origin:'https://example.com',session_id:'session_a',run_id:'run_a',grant_id:'grant_a',
    page_version:'page:0',generation:0,navigationGeneration:0,mainFrameId:'main',elements:new Map([['element_0',10]]),requests:new Map(),diagnostics:[],busy:false};
  engine.tabs.set(7,state);
  engine.snapshot = async()=>({page_version:'page:0',url:'https://example.com/a',title:'示例',text:'页面正文',viewport:{width:800,height:600,device_pixel_ratio:1},scroll:{x:0,y:0}});
  engine.observe = async()=>({browser_id:browser,tab_id:7,...await engine.snapshot(),observed_at:new Date().toISOString(),elements:[],elements_truncated:false});
  engine.element = async()=>({backendNodeId:10,box:{x:40,y:50,visible:true,unobstructed:true,editable:true,password:false,tag:'input',input_type:'text'}});
  const message = (operation,arguments_={}) => ({type:'command',id:'test',session_id:'session_a',run_id:'run_a',grant_id:'grant_a',operation,
    arguments:{browser_id:browser,tab_id:7,page_version:'page:0',...arguments_}});
  return {engine,state,sent,revoked,message};
}
test('来源拒绝内部页、文件页和内嵌凭据',()=>{
  assert.equal(pageOrigin('https://example.com:443/a'),'https://example.com');
  for (const url of ['chrome://settings','file:///secret','https://name:password@example.com']) assert.throws(()=>pageOrigin(url),BrowserFailure);
});
test('诊断 URL 不保存查询令牌、片段或请求正文',()=>{
  assert.equal(diagnosticUrl('https://example.com/search?token=SECRET#SECRET'),'https://example.com/search');
  const {engine,state}=fixture();
  engine.event(7,'Network.requestWillBeSent',{requestId:'r',request:{url:'https://example.com/a?secret=SECRET',method:'POST',headers:{Authorization:'SECRET'},postData:'SECRET'}});
  engine.event(7,'Network.responseReceived',{requestId:'r',type:'Fetch',response:{url:'https://example.com/a?secret=SECRET',status:403,headers:{Cookie:'SECRET'}}});
  engine.event(7,'Runtime.consoleAPICalled',{type:'error',args:[{type:'string',value:'SECRET'}]});
  assert.equal(JSON.stringify([...state.requests.values(),...state.diagnostics]).includes('SECRET'),false);
});
test('错误会话、授权或浏览器实例均不会发送动作',async()=>{
  const {engine,sent,message}=fixture();
  for (const patch of [{run_id:'other'},{session_id:'other'},{grant_id:'other'}]) await assert.rejects(engine.command({...message('click',{element_id:'element_0'}),...patch}),e=>e.code==='browser_not_authorized'&&!e.executed);
  await assert.rejects(engine.command(message('click',{browser_id:'browser_other',element_id:'element_0'})));
  assert.equal(sent.length,0);
});
test('陈旧页面版本在发出输入前被拒绝',async()=>{
  const {engine,sent,message}=fixture();
  await assert.rejects(engine.command(message('type',{page_version:'old',element_id:'element_0',text:'内容'})),e=>e.code==='browser_stale_observation'&&!e.executed);
  assert.equal(sent.length,0);
});
test('普通输入采用固定 Input.insertText，不接受任意脚本',async()=>{
  const {engine,sent,message}=fixture();
  const result=await engine.command(message('type',{element_id:'element_0',text:'中文输入'}));
  assert.equal(result.action_result.observed_after_action,true);
  assert.ok(sent.some(item=>item.method==='Input.insertText'&&item.params.text==='中文输入'));
  await assert.rejects(engine.command(message('evaluate',{script:'steal()'})),e=>e.code==='browser_operation');
  assert.equal(sent.some(item=>item.params.expression==='steal()'),false);
});
test('密码框不接收输入，跨来源导航不发出请求',async()=>{
  const {engine,sent,message}=fixture();
  engine.element=async()=>({backendNodeId:10,box:{editable:true,password:true}});
  await assert.rejects(engine.command(message('type',{element_id:'element_0',text:'SECRET'})),e=>e.code==='browser_sensitive_input'&&!e.executed);
  await assert.rejects(engine.command(message('navigate',{url:'https://other.example/a'})),e=>e.code==='browser_origin_grant'&&!e.executed);
  assert.equal(sent.length,0);
});
test('动作发送后观察失败保留已执行事实',async()=>{
  const {engine,message}=fixture();
  engine.observe=async()=>{throw new BrowserFailure('browser_page_changing','页面仍在变化');};
  await assert.rejects(engine.command(message('click',{element_id:'element_0'})),e=>e.executed===true);
});
test('同标签页并行操作拒绝，释放恢复视口并解除附加',async()=>{
  const {engine,state,sent,revoked,message}=fixture(); state.busy=true;
  await assert.rejects(engine.command(message('observe')),e=>e.code==='browser_busy');
  state.busy=false;
  assert.equal((await engine.command(message('release'))).released,true);
  assert.equal(engine.tabs.has(7),false);
  assert.ok(sent.some(item=>item.method==='Emulation.clearDeviceMetricsOverride'));
  assert.equal(revoked.length,1);
});
test('同文档导航也使旧元素映射失效',()=>{
  const {engine,state}=fixture();
  engine.event(7,'Page.navigatedWithinDocument',{frameId:'main',url:'https://example.com/new'});
  assert.equal(state.elements.size,0); assert.equal(state.generation,1);
});
test('PNG 头返回实际像素尺寸并拒绝伪格式',()=>{
  const header=Buffer.alloc(24); Buffer.from([137,80,78,71,13,10,26,10]).copy(header); header.writeUInt32BE(300,16); header.writeUInt32BE(200,20);
  assert.deepEqual(pngSize(header.toString('base64')),{width:300,height:200});
  assert.throws(()=>pngSize(Buffer.from('not PNG').toString('base64')),BrowserFailure);
});
test('扩展回执防并发重放、拒绝不同参数并限制大结果缓存',async()=>{
  const cache = new ReceiptCache(2,100); let calls=0;
  const message={id:'one',operation:'click'};
  const perform=async()=>{calls++;return {type:'result',id:'one',ok:true,data:{body:'x'.repeat(200)}};};
  const [first,second]=await Promise.all([cache.run(message,perform),cache.run(message,perform)]);
  assert.equal(first.ok,true); assert.equal(second.ok,true); assert.equal(calls,1);
  assert.equal((await cache.run(message,perform)).error.code,'browser_receipt_expired');
  assert.equal((await cache.run({...message,operation:'type'},perform)).error.code,'duplicate_call_id');
  await cache.run({id:'two'},async()=>({ok:true}));
  assert.equal((await cache.run({id:'three'},perform)).error.code,'browser_receipt_limit');
  assert.equal(calls,1);
});

test('导航须观察到主框架导航和可用新文档，超时不冒充完成',async()=>{
  const {engine,state,message}=fixture();
  engine.cdp=async(id,method)=>{
    if (method==='Page.navigate') engine.event(7,'Page.frameNavigated',{frame:{id:'main',url:'https://example.com/new'}});
    return {};
  };
  const oldSnapshot=engine.snapshot;
  engine.snapshot=async()=>({...await oldSnapshot(),ready_state:'complete'});
  assert.equal((await engine.command(message('navigate',{url:'https://example.com/new'}))).action_result.observed_after_action,true);
  await assert.rejects(engine.navigationSettled(state,state.navigationGeneration,1),e=>e.code==='browser_navigation_pending'&&e.executed);
});

test('固定开发公钥产生可复核扩展 ID，权限保持最小声明',()=>{
  const manifest=JSON.parse(readFileSync(new URL('../src/genesisai/app/assets/browser_extension/manifest.json',import.meta.url)));
  const identity=JSON.parse(readFileSync(new URL('../src/genesisai/app/assets/browser_extension/identity.json',import.meta.url)));
  const der=Buffer.from(manifest.key,'base64');
  assert.equal(createPublicKey({key:der,format:'der',type:'spki'}).asymmetricKeyType,'rsa');
  const hex=createHash('sha256').update(der).digest('hex');
  const id=[...hex.slice(0,32)].map(value=>String.fromCharCode(97+parseInt(value,16))).join('');
  assert.equal(id,identity.extension_id);
  assert.deepEqual(manifest.permissions,['activeTab','debugger','nativeMessaging']);
  assert.equal(manifest.host_permissions,undefined);
});

test('语义容器参与观察且交互元素优先，保留源码定位元数据',async()=>{
  const {engine,state}=fixture();
  const nodes=Array.from({length:125},(_,i)=>({id:i+1,interactive:i>=123,
    getBoundingClientRect:()=>({width:100,height:50,top:10,left:10,bottom:60,right:110}),
    matches:()=>i>=123}));
  let selected=[];
  engine.cdp=async(id,method,params)=>{
    if (method==='DOM.getDocument') return {root:{nodeId:1}};
    if (method==='DOM.querySelectorAll') {
      assert.ok(params.selector.includes('dialog')&&params.selector.includes('main')&&params.selector.includes('h6'));
      return {nodeIds:nodes.map(node=>node.id)};
    }
    if (method==='Accessibility.getFullAXTree') return {nodes:[]};
    if (method==='Runtime.evaluate') {
      selected=runInNewContext(params.expression,{document:{querySelectorAll:()=>nodes},innerWidth:800,innerHeight:600});
      return {result:{objectId:'selected'}};
    }
    if (method==='Runtime.getProperties') return {result:selected.map((node,i)=>({name:String(i),value:{objectId:String(node.id)}}))};
    if (method==='DOM.requestNode') return {nodeId:Number(params.objectId)};
    if (method==='DOM.describeNode') return {node:{backendNodeId:params.nodeId}};
    return {};
  };
  engine.box=async(s,id)=>({tag:id>=124?'button':'dialog',name:'节点'+id,input_type:null,
    dom_id:'node-'+id,classes:['layout-container'],bounds:{x:10,y:10,width:100,height:50}});
  const result=await BrowserEngine.prototype.observe.call(engine,state);
  assert.equal(result.elements.length,120);
  assert.equal(result.elements_truncated,true);
  assert.equal(result.elements[0].tag,'button');
  assert.equal(result.elements[2].tag,'dialog');
  assert.equal(result.elements[2].dom_id,'node-1');
  assert.deepEqual(result.elements[2].classes,['layout-container']);
});

test('元素检查读取最多六层祖先溢出样式，不采集值或任意脚本',async()=>{
  const {engine,state}=fixture();
  let parent=null;
  for(let i=0;i<9;i++) parent={tagName:'SECTION',id:'parent-'+i,classList:['bounded'],parentElement:parent,
    getBoundingClientRect:()=>({x:0,y:0,width:300,height:180}),value:'SECRET'};
  const element={parentElement:parent};
  engine.cdp=async(id,method,params)=>{
    if(method==='DOM.pushNodesByBackendIdsToFrontend') return {nodeIds:[10]};
    if(method==='CSS.getComputedStyleForNode') return {computedStyle:[{name:'overflow',value:'hidden'}]};
    if(method==='CSS.getMatchedStylesForNode') return {matchedCSSRules:[]};
    if(method==='DOM.resolveNode') return {object:{objectId:'target'}};
    if(method==='Runtime.callFunctionOn') return {result:{value:runInNewContext('('+params.functionDeclaration+').call(node)',{
      node:element,getComputedStyle:()=>({getPropertyValue:name=>name==='overflow'?'hidden':'180px'})})}};
    return {};
  };
  const result=await engine.inspect(state,'element_0');
  assert.equal(result.ancestors.length,6);
  assert.equal(result.ancestors[0].computed_style.overflow,'hidden');
  assert.equal(result.ancestors[0].bounds.height,180);
  assert.equal(JSON.stringify(result).includes('SECRET'),false);
});
