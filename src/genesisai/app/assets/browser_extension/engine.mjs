// 固定 CDP 操作集合；页面内容不具有执行指令或授权地位。
export class BrowserFailure extends Error {
  constructor(code, message, executed = false) {
    super(message); this.code = code; this.executed = executed;
  }
}
export const WORLD = 'GenesisAIObservation';
export const MAX_ELEMENTS = 120;
const INTERACTIVE = 'button,a[href],input:not([type="hidden"]),select,textarea,[role="button"],[role="link"],[role="checkbox"],[role="tab"],[role="combobox"],[role="menuitem"],[tabindex]:not([tabindex="-1"])';
const SELECTOR = INTERACTIVE + ',dialog,[role="dialog"],main,form,section,article,h1,h2,h3,h4,h5,h6';
const STYLES = ['display', 'visibility', 'position', 'overflow', 'overflow-x', 'overflow-y', 'z-index', 'opacity',
  'width', 'height', 'min-width', 'min-height', 'max-width', 'max-height', 'margin', 'padding', 'gap',
  'box-sizing', 'flex-direction', 'align-items', 'justify-content', 'font-size', 'color', 'background-color'];
const PICK_ELEMENTS = `(() => {
  const all = Array.from(document.querySelectorAll(${JSON.stringify(SELECTOR)}));
  const visible = [], containers = [], other = [], otherContainers = [];
  for (const node of all) { const r = node.getBoundingClientRect();
    const onscreen = r.width>0 && r.height>0 && r.bottom>0 && r.right>0 && r.top<innerHeight && r.left<innerWidth;
    (node.matches(${JSON.stringify(INTERACTIVE)}) ? (onscreen ? visible : other) : (onscreen ? containers : otherContainers)).push(node); }
  return visible.concat(other,containers,otherContainers).slice(0,${MAX_ELEMENTS});
})()`;
// 观察代码只在命名隔离世界运行，页面脚本不能重置其版本计数。
const MONITOR = `(() => {
  if (globalThis.__genesisMonitor) return;
  let revision = 0;
  const documentId = Date.now().toString(36) + Math.random().toString(36).slice(2);
  const changed = () => revision++, events = ['input','change','click','keydown','scroll','resize'];
  const observer = new MutationObserver(changed);
  observer.observe(document, {subtree:true, childList:true, attributes:true, characterData:true});
  for (const name of events) addEventListener(name, changed, true);
  Object.defineProperty(globalThis, '__genesisMonitor', {configurable:true, value: Object.freeze({
    version: () => documentId + ':' + revision,
    dispose: () => { observer.disconnect(); for (const name of events) removeEventListener(name,changed,true); delete globalThis.__genesisMonitor; },
    snapshot: () => ({page_version: documentId + ':' + revision, url: location.href, title: document.title, ready_state:document.readyState,
      viewport: {width: innerWidth, height: innerHeight, device_pixel_ratio: devicePixelRatio},
      scroll: {x: scrollX, y: scrollY}, text: (document.body?.innerText || '').slice(0,16000)})
  })});
})()`;
const BOX = `function() {
  const r = this.getBoundingClientRect();
  const x = Math.max(0, Math.min(innerWidth - 1, (Math.max(0,r.left) + Math.min(innerWidth,r.right))/2));
  const y = Math.max(0, Math.min(innerHeight - 1, (Math.max(0,r.top) + Math.min(innerHeight,r.bottom))/2));
  const hit = document.elementFromPoint(x,y), style = getComputedStyle(this);
  return {bounds:{x:r.x,y:r.y,width:r.width,height:r.height}, x,y,
    connected:this.isConnected, tag:this.tagName.toLowerCase(), input_type:this.getAttribute('type'),
    dom_id:String(this.id || '').slice(0,200), classes:Array.from(this.classList).slice(0,12).map(value=>value.slice(0,200)),
    name:(this.getAttribute('aria-label') || this.innerText || this.getAttribute('title') || '').slice(0,200),
    disabled:!!this.disabled, editable:this.isContentEditable || ['INPUT','TEXTAREA'].includes(this.tagName),
    password:this.tagName==='INPUT' && this.type==='password',
    visible:r.width>0 && r.height>0 && r.bottom>0 && r.right>0 && r.top<innerHeight && r.left<innerWidth
      && style.display!=='none' && style.visibility!=='hidden' && style.opacity!=='0',
    unobstructed:hit===this || this.contains(hit)};
}`;
const ANCESTORS = `function() {
  const result = [];
  for (let node=this.parentElement; node && result.length<6; node=node.parentElement) {
    const r=node.getBoundingClientRect(), style=getComputedStyle(node);
    result.push({tag:node.tagName.toLowerCase(),dom_id:String(node.id || '').slice(0,200),
      classes:Array.from(node.classList).slice(0,12).map(value=>value.slice(0,200)),
      bounds:{x:r.x,y:r.y,width:r.width,height:r.height},
      computed_style:Object.fromEntries(${JSON.stringify(STYLES)}.map(name=>[name,style.getPropertyValue(name).slice(0,1000)]))});
  }
  return result;
}`;
const KEYS = {Enter:13, Tab:9, Escape:27, ArrowUp:38, ArrowDown:40, ArrowLeft:37, ArrowRight:39,
  Backspace:8, Delete:46, Home:36, End:35, PageUp:33, PageDown:34, Space:32};
export function pageOrigin(url) {
  let value;
  try { value = new URL(url); } catch { throw new BrowserFailure('browser_invalid_url', '网页地址无效'); }
  if (!['http:', 'https:'].includes(value.protocol) || value.username || value.password)
    throw new BrowserFailure('browser_restricted_page', '仅支持无内嵌凭据的 HTTP/HTTPS 页面');
  return value.origin;
}
export function diagnosticUrl(url) {
  try { const value = new URL(url); return ['http:', 'https:'].includes(value.protocol) ? value.origin + value.pathname : '[受限地址]'; }
  catch { return '[未知地址]'; }
}
export function pngSize(data) {
  const raw = atob(data.slice(0, 32));
  if (raw.slice(0,8) !== '\x89PNG\r\n\x1a\n' || raw.length < 24) throw new BrowserFailure('browser_image_invalid', '截图未返回 PNG');
  const number = offset => ((raw.charCodeAt(offset) * 0x1000000) + (raw.charCodeAt(offset+1) << 16) + (raw.charCodeAt(offset+2) << 8) + raw.charCodeAt(offset+3));
  return {width:number(16), height:number(20)};
}
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

export class BrowserEngine {
  constructor(adapter, browserId, onRevoke = () => {}) {
    this.adapter = adapter; this.browserId = browserId; this.onRevoke = onRevoke; this.tabs = new Map();
  }
  async cdp(tabId, method, params = {}) { return this.adapter.send(tabId, method, params); }
  async attach(tab, session, grantId) {
    const origin = pageOrigin(tab.url);
    if (this.tabs.has(tab.id)) throw new BrowserFailure('browser_busy', '请先解除当前标签页授权');
    await this.adapter.attach(tab.id);
    const state = {tabId:tab.id, origin, session_id:session.session_id, run_id:session.run_id, grant_id:grantId,
      url:tab.url, title:tab.title || '', generation:0, navigationGeneration:0, elements:new Map(), diagnostics:[], requests:new Map(), scriptId:null, contextId:null, busy:false};
    this.tabs.set(tab.id, state);
    try {
      for (const domain of ['Page','DOM','Runtime','Accessibility','Network','CSS']) await this.cdp(tab.id, domain + '.enable');
      await this.cdp(tab.id, 'Page.setLifecycleEventsEnabled', {enabled:true});
      const script = await this.cdp(tab.id, 'Page.addScriptToEvaluateOnNewDocument', {source:MONITOR, worldName:WORLD});
      state.scriptId = script.identifier;
      await this.world(state);
      return state;
    } catch (error) { await this.detach(tab.id, '附加初始化失败'); throw error; }
  }
  async detach(tabId, reason = '用户解除控制') {
    const state = this.tabs.get(tabId);
    if (!state) return;
    this.tabs.delete(tabId);
    try { await this.cdp(tabId,'Runtime.evaluate',{expression:'globalThis.__genesisMonitor?.dispose()',contextId:state.contextId,returnByValue:true}); } catch {}
    try { if (state.scriptId) await this.cdp(tabId, 'Page.removeScriptToEvaluateOnNewDocument', {identifier:state.scriptId}); } catch {}
    try { await this.cdp(tabId, 'Emulation.clearDeviceMetricsOverride'); } catch {}
    try { await this.adapter.detach(tabId); } catch {}
    this.onRevoke(tabId, reason);
  }
  detached(tabId, reason) {
    if (this.tabs.delete(tabId)) this.onRevoke(tabId, reason || '浏览器调试已断开');
  }
  async world(state) {
    const tree = await this.cdp(state.tabId, 'Page.getFrameTree');
    const frame = tree.frameTree.frame;
    state.mainFrameId = frame.id;
    if (pageOrigin(frame.url) !== state.origin) {
      await this.detach(state.tabId, '页面跨越授权来源');
      throw new BrowserFailure('browser_origin_grant', '页面已跨越授权来源');
    }
    const world = await this.cdp(state.tabId, 'Page.createIsolatedWorld', {frameId:frame.id, worldName:WORLD});
    state.contextId = world.executionContextId;
    const initialized = await this.cdp(state.tabId, 'Runtime.evaluate', {expression:MONITOR, contextId:state.contextId, returnByValue:true});
    if (initialized.exceptionDetails) throw new BrowserFailure('browser_observation_failed', '不能建立隔离页面观察');
  }
  async snapshot(state) {
    await this.world(state);
    const result = await this.cdp(state.tabId, 'Runtime.evaluate', {expression:'globalThis.__genesisMonitor.snapshot()', contextId:state.contextId, returnByValue:true});
    if (result.exceptionDetails || !result.result?.value) throw new BrowserFailure('browser_observation_failed', '页面观察已失效');
    const value = result.result.value;
    value.page_version += ':' + state.generation;
    if (pageOrigin(value.url) !== state.origin) throw new BrowserFailure('browser_origin_grant', '页面已跨越授权来源');
    return value;
  }
  async box(state, backendNodeId) {
    const resolved = await this.cdp(state.tabId, 'DOM.resolveNode', {backendNodeId, executionContextId:state.contextId});
    const objectId = resolved.object?.objectId;
    if (!objectId) throw new BrowserFailure('browser_stale_element', '元素已失效，请重新观察');
    try {
      const result = await this.cdp(state.tabId, 'Runtime.callFunctionOn', {objectId, functionDeclaration:BOX, returnByValue:true});
      if (result.exceptionDetails || !result.result?.value?.connected) throw new BrowserFailure('browser_stale_element', '元素已脱离页面');
      return result.result.value;
    } finally { await this.cdp(state.tabId, 'Runtime.releaseObject', {objectId}); }
  }
  async observe(state, screenshot = false, clip = null) {
    for (let attempt = 0; attempt < 2; attempt++) {
      const before = await this.snapshot(state);
      const document = await this.cdp(state.tabId, 'DOM.getDocument', {depth:0});
      const selected = await this.cdp(state.tabId, 'DOM.querySelectorAll', {nodeId:document.root.nodeId, selector:SELECTOR});
      const ax = await this.cdp(state.tabId, 'Accessibility.getFullAXTree');
      const accessibility = new Map(ax.nodes.filter(node => !node.ignored).map(node => [node.backendDOMNodeId,node]));
      const elements = [], mapping = new Map();
      const picked = await this.cdp(state.tabId, 'Runtime.evaluate', {expression:PICK_ELEMENTS, contextId:state.contextId, objectGroup:'genesis-observe'});
      if (picked.exceptionDetails || !picked.result?.objectId) throw new BrowserFailure('browser_observation_failed', '页面元素采集失败');
      const properties = await this.cdp(state.tabId, 'Runtime.getProperties', {objectId:picked.result.objectId, ownProperties:true});
      for (const property of properties.result.filter(item => /^\d+$/.test(item.name) && item.value?.objectId).slice(0, MAX_ELEMENTS)) {
        try {
          const {nodeId} = await this.cdp(state.tabId, 'DOM.requestNode', {objectId:property.value.objectId});
          const {node} = await this.cdp(state.tabId, 'DOM.describeNode', {nodeId});
          const box = await this.box(state, node.backendNodeId);
          const accessible = accessibility.get(node.backendNodeId);
          const element_id = 'element_' + elements.length;
          elements.push({element_id, role:accessible?.role?.value || box.tag,
            name:String(accessible?.name?.value || box.name).slice(0,200), bounds:box.bounds, tag:box.tag, input_type:box.input_type,
            dom_id:box.dom_id, classes:box.classes});
          mapping.set(element_id, node.backendNodeId);
        } catch (error) { if (error.code === 'browser_origin_grant') throw error; }
      }
      await this.cdp(state.tabId, 'Runtime.releaseObjectGroup', {objectGroup:'genesis-observe'});
      let image = null;
      if (screenshot) {
        if (clip && (clip.scale !== 1 || clip.x < before.scroll.x || clip.y < before.scroll.y || clip.width < 1 || clip.height < 1
            || clip.x + clip.width > before.scroll.x + before.viewport.width || clip.y + clip.height > before.scroll.y + before.viewport.height))
          throw new BrowserFailure('browser_clip', '截图裁剪区域必须完全位于当前视口');
        const captured = await this.cdp(state.tabId, 'Page.captureScreenshot', {format:'png', captureBeyondViewport:false, fromSurface:true, ...(clip ? {clip} : {})});
        if (captured.data.length > 12 * 1024 * 1024) throw new BrowserFailure('browser_image_limit', '截图超过桥接限额，请缩小视口');
        image = {mime_type:'image/png', data:captured.data, ...pngSize(captured.data), device_pixel_ratio:before.viewport.device_pixel_ratio,
          clip, capture_beyond_viewport:false};
      }
      const after = await this.snapshot(state);
      if (before.page_version !== after.page_version) { await delay(30); continue; }
      state.elements = mapping; state.page_version = after.page_version; state.url = after.url; state.title = after.title;
      return {browser_id:this.browserId, tab_id:state.tabId, ...after, observed_at:new Date().toISOString(),
        elements, elements_truncated:selected.nodeIds.length > MAX_ELEMENTS, ...(image ? {screenshot:image} : {})};
    }
    throw new BrowserFailure('browser_page_changing', '观察期间页面发生变化，请等待稳定后重新观察');
  }
  async element(state, id, interactive = false) {
    const backendNodeId = state.elements.get(id);
    if (!backendNodeId) throw new BrowserFailure('browser_stale_element', '元素编号不属于最近观察');
    const box = await this.box(state, backendNodeId);
    if (interactive && (!box.visible || !box.unobstructed || box.disabled)) throw new BrowserFailure('browser_element_blocked', '元素不可见、被遮挡或禁用，请检查页面');
    return {backendNodeId, box};
  }
  async inspect(state, elementId) {
    const {backendNodeId, box} = await this.element(state, elementId);
    const front = await this.cdp(state.tabId, 'DOM.pushNodesByBackendIdsToFrontend', {backendNodeIds:[backendNodeId]});
    const nodeId = front.nodeIds[0];
    const computed = await this.cdp(state.tabId, 'CSS.getComputedStyleForNode', {nodeId});
    const matched = await this.cdp(state.tabId, 'CSS.getMatchedStylesForNode', {nodeId});
    const resolved = await this.cdp(state.tabId, 'DOM.resolveNode', {backendNodeId, executionContextId:state.contextId});
    const objectId = resolved.object?.objectId;
    if (!objectId) throw new BrowserFailure('browser_stale_element', '检查目标已失效');
    let ancestors;
    try {
      const result = await this.cdp(state.tabId, 'Runtime.callFunctionOn', {objectId,functionDeclaration:ANCESTORS,returnByValue:true});
      if (result.exceptionDetails || !Array.isArray(result.result?.value)) throw new BrowserFailure('browser_inspection_failed', '祖先容器检查失败');
      ancestors = result.result.value;
    } finally { await this.cdp(state.tabId,'Runtime.releaseObject',{objectId}); }
    return {element_id:elementId, dom_id:box.dom_id, classes:box.classes, bounds:box.bounds, ancestors,
      visible:box.visible, unobstructed:box.unobstructed, disabled:box.disabled,
      computed_style:Object.fromEntries(computed.computedStyle.filter(item => STYLES.includes(item.name)).map(item => [item.name,item.value])),
      matched_rules:(matched.matchedCSSRules || []).slice(-20).map(item => ({selector:item.rule.selectorList?.text || '',
        origin:item.rule.origin, properties:item.rule.style.cssProperties.filter(value => STYLES.includes(value.name)).map(value => ({name:value.name,value:value.value,important:!!value.important}))}))};
  }
  event(tabId, method, params) {
    const state = this.tabs.get(tabId); if (!state) return;
    const record = value => { state.diagnostics.push({observed_at:new Date().toISOString(), ...value}); state.diagnostics = state.diagnostics.slice(-100); };
    if (method === 'Page.frameNavigated' && !params.frame.parentId) {
      state.generation++; state.navigationGeneration++; state.mainFrameId = params.frame.id;
      state.elements.clear();
      try { if (pageOrigin(params.frame.url) !== state.origin) void this.detach(tabId, '页面跨越授权来源'); }
      catch { void this.detach(tabId, '页面进入受限地址'); }
    }
    if (method === 'Page.navigatedWithinDocument' && params.frameId === state.mainFrameId) {
      state.navigationGeneration++; state.generation++; state.elements.clear();
    }
    if (method === 'DOM.documentUpdated') { state.generation++; state.elements.clear(); }
    if (method === 'Runtime.exceptionThrown') {
      const detail = params.exceptionDetails;
      record({kind:'exception', category:detail.exception?.className || detail.text || '异常', url:diagnosticUrl(detail.url || state.url), line:detail.lineNumber, column:detail.columnNumber});
    }
    if (method === 'Runtime.consoleAPICalled' && ['error','warning','assert'].includes(params.type))
      record({kind:'console', level:params.type, argument_types:(params.args || []).map(item => item.type), message:'控制台参数正文未采集'});
    if (method === 'Network.requestWillBeSent') {
      state.requests.set(params.requestId, {url:diagnosticUrl(params.request.url), method:params.request.method});
      if (state.requests.size > 200) state.requests.delete(state.requests.keys().next().value);
    }
    if (method === 'Network.responseReceived') record({kind:'response', request_id:params.requestId, url:diagnosticUrl(params.response.url), status:params.response.status, resource_type:params.type});
    if (method === 'Network.loadingFailed') record({kind:'request_failed', request_id:params.requestId, ...(state.requests.get(params.requestId) || {}), error:String(params.errorText || '').slice(0,150), cancelled:!!params.canceled});
    if (method === 'Page.lifecycleEvent') record({kind:'lifecycle', name:params.name});
  }
  async key(state, key, shift = false, modifiers = null) {
    const code = key === 'a' ? 65 : KEYS[key];
    if (!code) throw new BrowserFailure('browser_key', '不支持该按键');
    const value = {key:key === 'Space' ? ' ' : key, code:key === 'Space' ? 'Space' : key === 'a' ? 'KeyA' : key,
      windowsVirtualKeyCode:code, nativeVirtualKeyCode:code, modifiers:modifiers ?? (shift ? 8 : 0)};
    await this.cdp(state.tabId, 'Input.dispatchKeyEvent', {type:'keyDown', ...value});
    await this.cdp(state.tabId, 'Input.dispatchKeyEvent', {type:'keyUp', ...value});
  }
  async navigationSettled(state, generation, timeout = 15000) {
    // 导航发送回执不代表页面完成；必须看到主框架导航事件及可观察的新文档。
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      if (!this.tabs.has(state.tabId)) throw new BrowserFailure('browser_revoked', '导航期间控制已解除');
      if (state.navigationGeneration > generation) {
        try {
          const value = await this.snapshot(state);
          if (['interactive','complete'].includes(value.ready_state)) return;
        } catch (error) {
          if (['browser_origin_grant','browser_restricted_page','browser_revoked'].includes(error.code)) throw error;
        }
      }
      await delay(100);
    }
    throw new BrowserFailure('browser_navigation_pending', '导航已发送，但尚未确认新页面可观察；请重新观察，不要重发导航', true);
  }
  async command(message) {
    const {operation, arguments:args} = message;
    const state = this.tabs.get(args?.tab_id);
    if (!state || args.browser_id !== this.browserId || state.grant_id !== message.grant_id
      || state.session_id !== message.session_id || state.run_id !== message.run_id)
      throw new BrowserFailure('browser_not_authorized', '标签页未授权给此任务');
    if (state.busy) throw new BrowserFailure('browser_busy', '标签页已有操作在执行');
    state.busy = true; let executed = false;
    try {
      if (operation === 'release') { await this.detach(state.tabId, '任务释放控制'); return {released:true,browser_id:this.browserId,tab_id:state.tabId}; }
      if (operation === 'observe') return await this.observe(state);
      const current = await this.snapshot(state);
      if (operation === 'wait') {
        const deadline = Date.now() + Math.min(20, args.timeout_seconds || 15) * 1000;
        let snapshot = current;
        while (args.text ? !snapshot.text.includes(args.text) : snapshot.page_version === args.page_version) {
          if (!this.tabs.has(state.tabId)) throw new BrowserFailure('browser_revoked', '等待期间控制已解除');
          if (Date.now() >= deadline) throw new BrowserFailure('browser_wait_timeout', '页面未在时限内出现指定状态');
          await delay(100); snapshot = await this.snapshot(state);
        }
        return await this.observe(state);
      }
      if (args.page_version !== current.page_version || args.page_version !== state.page_version)
        throw new BrowserFailure('browser_stale_observation', '页面已变化，请重新观察后操作');
      if (operation === 'screenshot') return await this.observe(state, true, args.clip || null);
      if (operation === 'diagnostics') return {...await this.observe(state), diagnostics:{events:state.diagnostics.slice(-50), headers_collected:false, bodies_collected:false, console_values_collected:false}};
      if (operation === 'inspect') {
        const inspection = await this.inspect(state, args.element_id);
        const observed = await this.observe(state);
        if (observed.page_version !== args.page_version) throw new BrowserFailure('browser_stale_observation', '检查期间页面变化，请重新观察');
        return {...observed, inspection};
      }
      if (operation === 'navigate') {
        if (pageOrigin(args.url) !== state.origin) throw new BrowserFailure('browser_origin_grant', '跨来源导航需要用户重新授权');
        const navigationGeneration = state.navigationGeneration;
        executed = true; const result = await this.cdp(state.tabId, 'Page.navigate', {url:args.url});
        if (result.errorText) throw new BrowserFailure('browser_navigation', '浏览器导航失败');
        await this.navigationSettled(state, navigationGeneration);
      } else if (['click','hover','type'].includes(operation)) {
        const target = await this.element(state, args.element_id, true);
        if (operation === 'type' && (!target.box.editable || target.box.password || target.box.input_type === 'file'))
          throw new BrowserFailure('browser_sensitive_input', '只支持普通可编辑文本，密码与文件上传由用户处理');
        if ((await this.snapshot(state)).page_version !== args.page_version || !this.tabs.has(state.tabId))
          throw new BrowserFailure('browser_stale_observation', '元素检查后页面变化，动作尚未发送');
        executed = true;
        if (operation === 'type') {
          await this.cdp(state.tabId, 'DOM.focus', {backendNodeId:target.backendNodeId});
          if (args.clear) { await this.key(state, 'a', false, 2); await this.key(state, 'Backspace'); }
          await this.cdp(state.tabId, 'Input.insertText', {text:args.text});
        } else {
          const position = {x:target.box.x,y:target.box.y};
          await this.cdp(state.tabId, 'Input.dispatchMouseEvent', {type:'mouseMoved',...position});
          if (operation === 'click') {
            await this.cdp(state.tabId, 'Input.dispatchMouseEvent', {type:'mousePressed',button:'left',clickCount:1,...position});
            await this.cdp(state.tabId, 'Input.dispatchMouseEvent', {type:'mouseReleased',button:'left',clickCount:1,...position});
          }
        }
      } else if (operation === 'scroll') {
        executed = true;
        await this.cdp(state.tabId, 'Input.dispatchMouseEvent', {type:'mouseWheel',x:current.viewport.width/2,y:current.viewport.height/2,deltaX:args.delta_x || 0,deltaY:args.delta_y});
      } else if (operation === 'key') {
        const focus = await this.cdp(state.tabId, 'Runtime.evaluate', {expression:'!!document.activeElement?.matches("input[type=password]")', contextId:state.contextId, returnByValue:true});
        if (focus.result?.value) throw new BrowserFailure('browser_sensitive_input', '密码框中的键盘交互由用户处理');
        executed = true; await this.key(state,args.key,args.shift);
      }
      else if (operation === 'viewport') {
        executed = true;
        await this.cdp(state.tabId, 'Emulation.setDeviceMetricsOverride', {width:args.width,height:args.height,deviceScaleFactor:args.device_pixel_ratio || 1,mobile:false});
      } else throw new BrowserFailure('browser_operation', '不允许任意脚本或未知浏览器操作');
      await delay(70);
      if (!this.tabs.has(state.tabId)) throw new BrowserFailure('browser_revoked', '动作后页面跨越来源或控制已解除');
      const observed = await this.observe(state);
      return {...observed, action_result:{operation,executed:true,observed_after_action:true,task_complete_not_asserted:true}};
    } catch (error) { if (executed) error.executed = true; throw error; }
    finally { state.busy = false; }
  }
}
