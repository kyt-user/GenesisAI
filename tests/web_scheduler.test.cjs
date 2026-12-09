// 保存回执与本地草稿的竞态验收，避免异步刷新擦掉用户随后输入的任务。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const vm = require('node:vm');
const source = readFileSync(resolve(__dirname, '../src/genesisai/app/assets/web/scheduler.js'), 'utf8');
function form() {
  const nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, {value:'', checked:true, addEventListener(){}, reset(){this.resets = (this.resets || 0) + 1;}});
    return nodes.get(id);
  };
  let reply;
  const context = vm.createContext({$, labels:{}, state:{epoch:1}, show(){}, announce(){},
    command:()=>new Promise(resolve=>{reply=resolve;})});
  vm.runInContext(source, context);
  $('schedule-kind').value='once'; $('schedule-name').value='原草稿';
  $('schedule-at').value='2026-12-10T09:00:00+08:00';
  return {$, run:code=>vm.runInContext(code, context), reply:()=>reply({status:'completed'})};
}
test('保存完成后保留请求期间输入的新草稿',async()=>{
  const page=form(); const pending=page.run('saveSchedule({preventDefault(){}})');
  page.$('schedule-name').value='下一件事'; page.reply(); await pending;
  assert.equal(page.$('schedule-name').value,'下一件事'); assert.equal(page.$('schedule-form').resets,undefined);
});
test('保存完成后仅清空同一份未修改草稿',async()=>{
  const page=form(); const pending=page.run('saveSchedule({preventDefault(){}})');
  page.reply(); await pending; assert.equal(page.$('schedule-form').resets,1);
});
test('切换编辑对象或断开连接后不清空表单',async()=>{
  for (const change of ['schedules.editing="another"','state.epoch++']) {
    const page=form(); const pending=page.run('saveSchedule({preventDefault(){}})');
    page.run(change); page.reply(); await pending; assert.equal(page.$('schedule-form').resets,undefined);
  }
});
