// 网页提交协议回归：故障注入只替换 HTTP 与状态刷新，不启动浏览器或模型。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const vm = require('node:vm');
const source = readFileSync(resolve(__dirname, '../src/genesisai/app/assets/web/app.js'), 'utf8');

function client(fetch) {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {hidden:false, value:'', textContent:'', dataset:{},
      setAttribute(){}, addEventListener(){}, focus(){}, contains(){return false;}});
    return elements.get(id);
  };
  const context = vm.createContext({document:{getElementById:element}, fetch, crypto:require('node:crypto').webcrypto,
    AbortController, setTimeout, clearTimeout, confirm:()=>true});
  vm.runInContext(source + '\nstate.token="fixture"; refresh=async()=>{};', context);
  return {run:code=>vm.runInContext(code, context), elements, context};
}
const response = (status, data) => ({ok:status < 400, status, json:async()=>data});

test('连接丢失后的重试保持请求编号和正文，期间拒绝新的任务', async()=>{
  const calls=[];
  const app=client(async(path, options)=>{
    calls.push(JSON.parse(options.body));
    if(calls.length===1) throw new TypeError('connection lost');
    return response(202,{status:'queued',result:null});
  });
  assert.equal(await app.run('command("submit",{text:"任务一"})'),null);
  assert.equal(await app.run('command("submit",{text:"任务二"})'),null);
  assert.equal(calls.length,1);
  await app.run('command(null,null,null,state.pending)');
  assert.deepEqual(calls[1],calls[0]);
  assert.equal(app.run('state.pending'),null);
});

test('HTTP 500 的执行结果仍未知，不能放弃原请求编号',async()=>{
  const app=client(async()=>response(500,{error:{message:'内部错误'}}));
  await app.run('command("submit",{text:"可能已经执行"})');
  assert.ok(app.run('state.pending.request_id'));
  assert.equal(app.elements.get('retry').hidden,false);
});

test('明确的权限拒绝清除本次重试，不保留待执行命令',async()=>{
  const app=client(async()=>response(403,{error:{message:'未授权'}}));
  await app.run('command("submit",{text:"任务"})');
  assert.equal(app.run('state.pending'),null);
  assert.equal(app.elements.get('retry').hidden,true);
});

test('已受理后刷新失败仍返回回执，防止草稿被误当成未提交',async()=>{
  const app=client(async()=>response(202,{status:'queued',request_id:'accepted'}));
  app.run('refresh=async()=>{throw new Error("offline")};');
  const receipt=await app.run('command("submit",{text:"已提交"})');
  assert.equal(receipt.request_id,'accepted');
  assert.equal(app.run('state.pending'),null);
  assert.match(app.elements.get('error').textContent,/操作已受理/);
});

test('断开连接清除令牌，但保留未知提交供再次连接核对',async()=>{
  const app=client(async()=>{throw new TypeError('offline');});
  await app.run('command("submit",{text:"待核对"})');
  const identity=app.run('state.pending.request_id');
  app.run('disconnect()');
  assert.equal(app.run('state.token'),'');
  assert.equal(app.run('state.pending.request_id'),identity);
  assert.equal(app.elements.get('retry').hidden,true);
});

test('服务重启后返回中断回执时不宣称操作成功',async()=>{
  const app=client(async()=>response(202,{status:'interrupted',error:{message:'需要核对恢复'}}));
  assert.equal(await app.run('command("submit",{text:"未自动重放"})'),null);
  assert.equal(app.elements.get('error').textContent,'需要核对恢复');
});
