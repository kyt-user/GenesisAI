const node = id => document.getElementById(id);
let state = null;
function render(value) {
  state = value;
  node('status').textContent = value.connected ? '已连接本机 GenesisAI 服务' : '未连接：' + (value.connection_issue || '点击连接本机服务');
  node('tab').textContent = value.current_tab ? `${value.current_tab.title}\n${value.current_tab.url}\n${value.current_tab.authorized ? '此标签页已授权' : '此标签页尚未授权'}` : '没有可用标签页';
  const selected = node('session').value;
  node('session').replaceChildren();
  for (const item of value.sessions) {
    const option = document.createElement('option'); option.value = JSON.stringify([item.session_id,item.run_id]);
    option.textContent = `${item.goal}（${item.session_id.slice(-8)}）`;
    node('session').append(option);
  }
  if (!value.sessions.length) { const option = document.createElement('option'); option.value=''; option.textContent='请在 GenesisAI 启动当前任务'; node('session').append(option); }
  if ([...node('session').options].some(item => item.value === selected)) node('session').value=selected;
  node('grant').disabled = !value.connected || !value.sessions.length || !!value.current_tab?.authorized;
  node('revoke').disabled = !value.current_tab?.authorized;
  node('stop').disabled = !value.authorized_tabs.length;
  node('diagnostic').textContent = JSON.stringify({extension_id:value.extension_id,browser_id:value.browser_id,authorized_tabs:value.authorized_tabs},null,2);
}
async function act(action) {
  node('error').textContent='';
  const message = {action};
  if (action==='grant') { const [session_id,run_id]=JSON.parse(node('session').value); Object.assign(message,{session_id,run_id}); }
  const response = await chrome.runtime.sendMessage(message);
  if (!response.ok) throw new Error(response.error);
  render(response.data);
}
for (const action of ['connect','refresh','grant','revoke','stop']) node(action).addEventListener('click',() => {
  void act(action).catch(error => {node('error').textContent=String(error.message || error);});
});
void act('state').catch(error => {node('error').textContent=String(error.message || error);});
