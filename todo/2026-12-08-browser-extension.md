# 浏览器插件与登录态复用实施待办

日期：2026-12-08；更新：2026-12-09。状态：首版本机底座、默认工具注册及离线/真实本机协议链路已实现，扩展安装与真实浏览器登录态验收待用户最终授权。详见[实现审计与验收边界](2026-12-09-browser-extension-followup.md)。

## 用户目标与当前能力

用户希望 GenesisAI 操作日常使用的浏览器并复用现有登录态。当前 `render_web_page` 会启动独立的无头 Chromium 与新上下文，仅进行受控 GET 读取，不复用日常浏览器登录态，也不提供通用点击和表单操作。

建议让插件连接用户正在使用的浏览器配置，在该配置的已授权标签页中操作。网站通过浏览器原有会话处理登录；无需把 Cookie、登录令牌或浏览器用户目录导出到 GenesisAI。不同配置、隐私窗口及不同机器的登录态不自动共享。

## 已确认架构

CLI / 网页 / 定时任务 → GenesisAI 统一运行内核 → 浏览器服务 → 本机原生桥接程序 ↔ Native Messaging ↔ 浏览器扩展 ↔ CDP ↔ 已授权标签页。

- 内核继续负责目标、计划、权限、审批与运行记录。
- 插件负责标签页连接、页面观察、执行动作和返回结果，不另建一套 Agent 或调度器。
- 页面操作采用观察、选择目标、执行、再次观察的循环，不能把指令发送成功当作操作完成。
- 优先评估桌面 Chrome 与 Edge 的 Manifest V3 扩展；实际版本兼容需验证。
- 浏览器服务统一维护授权、任务目标、调用记录和长期连接；CLI 与网页呈现同一份业务状态。扩展观察并上报连接、标签页及页面状态，不自行维护任务事实。
- 原生桥接程序只转发消息，不创建另一套 Agent 或调度器。浏览器服务随 GenesisAI 运行，不依赖未来的后台管家功能。
- 现有工具经过受管工作进程执行，浏览器工具每次向运行服务提交请求；长期连接不绑定某次工具工作进程的生命周期。运行服务与桥接程序之间的本机通信细节在实现时确定。

## 控制方式

首版采用 `chrome.debugger` 提供的 CDP 能力，获取 DOM 与可访问性信息，执行输入、滚动及截图等操作。该接口能附加现有标签页，需要显式的 debugger 权限，浏览器会显示调试提示；并非全部 CDP 能力都可用。见 [Chrome debugger 文档](https://developer.chrome.com/docs/extensions/reference/api/debugger)。

不把任意脚本执行作为默认模型接口。先提供观察、导航、点击、输入、滚动、等待与截图等有明确目标的动作，并记录实际执行结果。页面跳转后使旧元素标识失效，动作绑定浏览器实例、标签页和页面版本，防止操作到另一个页面。

## 通信方式

首版确认采用 Native Messaging 连接扩展与本机原生宿主，并提供宿主安装、注册和连接诊断。注册信息限制允许接入的扩展 ID；运行服务与宿主之间也需要校验连接身份，普通网页不能直接发送执行命令。需要处理扩展生命周期、断连、请求超时、命令回执与重连。见 [Native Messaging 文档](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging)。

Native Messaging 只连接本机程序，不直接承担远程服务器通信。未来服务器部署再补用户电脑连接端与服务器之间的配对及受保护远程连接，当前不实施。

现有无登录网页读取工具与登录浏览器操作服务不同用途，不能把前者的只读网络权限直接扩大成带登录态的浏览器控制权限。

## 首版范围与边界

- 用户通过插件明确选择允许操作的标签页，显示连接状态、当前目标并提供停止与解除控制入口。
- `activeTab` 可用于用户手势授予的临时页面访问，但不能把它误当成 debugger 权限的限制；插件仍需自行约束可控制的标签页与来源。见 [activeTab 文档](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab)。
- 先验证读取登录后页面、导航、点击、输入、滚动、截图及操作后的状态核对；上传、下载与复杂跨框架交互再单独确定范围。
- 页面内容作为观察数据，不获得系统指令或授权地位；发送、提交、购买、删除等实际动作继续按任务权限处理。
- 不以导出 Cookie 或关闭浏览器安全检查解决接入问题；登录过期、验证码、二次验证及受限页面应明确交还用户处理。
- 同一标签页避免多个任务同时控制；用户手动操作、页面跳转或解除连接后，需要重新观察并核对目标。
- 不保证所有网站均可自动操作；浏览器内部页面、企业策略、站点风控和调试断开需要明确报错。
- 浏览器关闭时连接不可用。定时任务遇到浏览器离线时应记录阻塞或失败，不得冒充已执行。
- 若内核未来部署在服务器，仍需浏览器所在电脑上的连接端与显式远程配对；服务器不能直接继承该电脑的登录态，此远程链路不是首版本机接入的默认范围。

## 使用流程

用户已在浏览器登录网站 → 点击插件授权某个标签页 → 在 CLI 或网页下达任务 → GenesisAI 通过插件读取和操作 → 两个入口展示同一任务进度 → 用户随时停止或接管。

首批网站与实际验收浏览器在实施时选定。工具名称与参数仍可按现有工具契约调整。

## 实施顺序与验收待办

下面完成标记表示源码与离线/本机链路验证，不代表已经在真实浏览器中验收。真实登录态操作、CLI/网页联合展示和定时任务接入仍保留单独验收项。

- [x] 实现 MV3 扩展、原生桥接程序与 GenesisAI 浏览器服务，提供连接状态和已授权标签页；真实 TCP/stdio 与离线扩展回执已验证。
- [x] 支持为任务选择目标标签页；观察结果包含网址、标题、可交互元素编号与页面版本，页面变化后拒绝失效目标。
- [x] 实现导航、点击、输入、滚动、等待页面变化和按需截图；动作后重新观察，未知回执不冒充成功。真实 CDP 兼容验收仍待执行。
- [ ] 跑通一条实际流程：读取已登录页面 → 输入搜索词 → 点击搜索 → 读回结果，保持现有浏览器登录态。
- [x] 将三个浏览器工具接入默认受信任目录和发现/授权/执行记录；由运行服务持有长期连接，工作进程仅使用宿主 RPC。
- [x] 同一标签页串行执行动作，任务结束时释放控制；实现 popup 停止/解除入口，服务生命周期测试通过。
- [x] 实现标签页关闭、页面跳转、用户停止、连接断开与超时处置；离线测试确认未知动作不自动重放，真实浏览器分支仍待验收。
- [ ] 与多入口服务集成后，CLI 和网页显示同一任务进度、审批及执行结果。
- [ ] 定时任务复用同一组工具；浏览器离线时明确记录无法执行，重启补跑前重新检查浏览器连接与授权条件。

## ChatGPT 已安装扩展的实现参考

后续开发用途见 [UI 调试与自身构建升级待办](2026-12-08-ui-debugging.md)：复用本浏览器服务，补充元素检查、运行诊断与视觉验证，不另建连接链路。

核对日期：2026-12-08。对象为本机 Edge 中的 ChatGPT 扩展 `odlomjlbamekndcpllcnffbgeohgkmjh`，版本 `1.26.1021.11019`，以及本机 `openai-bundled/chrome/26.1201.41126` 插件包。结论仅覆盖这些发布包的静态代码和配置；未执行浏览器操作，也未读取 Cookie 或登录凭据。官方说明确认该扩展支持操作现有标签页和已登录会话，见 [ChatGPT 浏览器扩展说明](https://learn.chatgpt.com/docs/chrome-extension)。

| 环节 | 已读文件与可搜索的代码入口 | 已确认的职责 |
| --- | --- | --- |
| 扩展声明 | 扩展目录 `manifest.json` | Manifest V3，后台入口 `background.js`，声明 `debugger`、`nativeMessaging`、`offscreen` 等权限 |
| 本机通信 | `background.js`：`chrome.runtime.connectNative` | 连接原生宿主；监听消息及断连，按请求 ID 匹配结果，管理超时与重连 |
| 宿主注册 | 本机 `OpenAI/extension/com.openai.codexextension.json` | 宿主名 `com.openai.codexextension`，通信类型 `stdio`，限制允许连接的 Chrome 与 Edge 扩展 ID；本机路径指向 `codex-chrome-native-host.exe` |
| 标签页控制 | `background.js`：`chrome.debugger.attach`、`chrome.debugger.sendCommand` | 附加标签页或调试目标，转发 CDP 方法与参数 |
| 页面观察 | `chunks/js-kernel-host-B4ilWFF8.js`：`DOMSnapshot.captureSnapshot`、`Accessibility.getFullAXTree` | 获取 DOM 快照和可访问性树，处理框架及页面节点信息 |
| 输入与截图 | 同上：`Input.dispatchMouseEvent`、`Input.dispatchKeyEvent`、`Page.captureScreenshot` | 鼠标、滚动、键盘事件及页面截图 |
| 执行环境 | `chunks/js-kernel-offscreen-7jIPJNl2.js`：`js-kernel-host.html`、`MessageChannel` | 通过隐藏页面、iframe 与消息通道承载执行环境 |
| 上层工具 | 插件包 `scripts/browser-client.mjs`：`dom_cua_get_visible_dom`、`dom_cua_keypress`、`tabs_content` | 提供带浏览器与标签页标识的工具命令和参数结构 |

已经证实的浏览器侧链路为：本机原生宿主 ↔ Native Messaging ↔ 扩展 ↔ chrome.debugger / CDP ↔ 现有标签页。桌面应用到原生宿主的完整内部通信实现尚未确认，不推测其协议。

下面是依据已读代码整理的最小调用示意，各调用属于不同环节，并非可直接运行的完整程序：

```javascript
// 连接已注册的本机宿主。
const port = chrome.runtime.connectNative("com.openai.codexextension");
// 附加目标标签页，随后通过 CDP 发送动作。
await chrome.debugger.attach({ tabId }, "1.3");
await chrome.debugger.sendCommand({ tabId }, "Input.dispatchMouseEvent", params);
```

登录态复用来自操作原有浏览器配置中的标签页。对 GenesisAI 有参考价值的是本机连接、标签页控制、页面观察、动作回执这几个环节；产品特有的侧边栏、历史与书签能力不必一并实现。现有发布包中的 JavaScript 已压缩，未找到原始 TypeScript 或 source map，原生宿主为编译后的可执行文件；这次查阅不等于获得完整工程源码。
