# GenesisAI 已授权标签页扩展

当前版本 0.1.0，协议版本 1，目标为 Windows 桌面 Chrome/Edge（声明最低 Chromium 118）。源码和离线链路已验证，真实浏览器安装、登录态流程与 UI 修复验收仍需执行。不能用离线 CDP 替身的测试结果替代真实浏览器兼容结论。

## 身份与权限

固定开发扩展 ID：`pifpifeecohfhgichcighmlafhfaldid`。`manifest.json` 的 `key` 是 RSA SPKI 公钥，`identity.json` 保存公钥摘要及 ID 推导方式。生成过程中没有保存私钥。这是本地开发身份，不提供发布签名或源码真实性证明；最终安装前仍要核对源码目录和浏览器显示的 ID。[Chrome 的 key 字段说明](https://developer.chrome.com/docs/extensions/reference/manifest/key)支持通过公钥固定开发扩展 ID。

完整权限只有三项：

| 权限 | 具体用途 | 实际边界 |
| --- | --- | --- |
| `activeTab` | 用户点击扩展后读取当前页地址/标题，展示待授权对象 | 用户手势触发；不能把此权限当成 `debugger` 的能力限制 |
| `debugger` | 对明确授权的标签页读取 DOM/可访问性信息、截图、输入、检查样式及有限诊断 | 浏览器会显示调试提示；扩展同时核验任务、运行、标签页、来源及页面版本 |
| `nativeMessaging` | 连接 `com.genesisai.browser` 本机宿主 | 宿主清单只允许准确的固定扩展 ID，Broker 另校验本机随机令牌 |

没有 `cookies`、`storage`、`tabs`、`scripting`、下载、浏览历史或 `<all_urls>` 主机权限。当前页访问使用用户已有浏览器会话，不导出 Cookie、浏览器配置或登录令牌。诊断不采集网络头、请求/响应正文或控制台参数值。已授权页面的可见文字、元素与按需截图会作为任务观察数据进入会话。

官方边界说明：[debugger](https://developer.chrome.com/docs/extensions/reference/api/debugger)、[activeTab](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab)、[Native Messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging)。

## 安装材料与手动启用

完整扩展源码目录为 `src/genesisai/app/assets/browser_extension/`，加载时选择该目录。原生 Python 入口为 `genesisai.core.browser.native_host:main`；本地包安装后生成 `genesisai-browser-host.exe`。宿主只收发标准输入/输出协议帧，诊断仅向 stderr 输出固定错误码。

以下示例先生成材料，**不会安装扩展、修改注册表或启用扩展身份**。`--root` 必须等于目标 `ApplicationService.root`，不要填写前端工作区。实际验收驱动使用独立根目录时，其服务根为所传验收目录下的 `state`。

```powershell
.venv\Scripts\python.exe -m genesisai.core.browser.installation prepare `
  --directory E:\PROJECT\GenesisAI\temp\browser-install-review-20261209 `
  --root E:\PROJECT\GenesisAI\temp\ui-self-repair-20261209\state `
  --extension-id pifpifeecohfhgichcighmlafhfaldid
```

材料包括 `com.genesisai.browser.json`（宿主入口及 allowed_origins）、`bridge.json`（准确服务根及扩展 ID）、`chrome-native-host.reg` 与 `edge-native-host.reg`（仅当前用户注册表）。重复生成同样内容允许；遇到不同内容拒绝覆盖。

2026-12-09 已按上述准确路径生成材料，入口为 `E:\PROJECT\GenesisAI\.venv\Scripts\genesisai-browser-host.exe`。用户明确授权后已执行 activate 并导入 Edge 注册；扩展尚未加载。自动化工具禁止控制扩展管理页，需要用户手动完成加载。首轮只授权 `http://127.0.0.1:8767/` 本地测试页。

在用户确认后，手动完成以下步骤：

1. 在所选浏览器扩展页加载源码目录，核对扩展 ID、版本、三项权限及调试提示。
2. 执行 `python -m genesisai.core.browser.installation activate --directory <已复核材料目录>`。此步骤会向该服务根的 `browser/allowed_extensions.json` 增加固定 ID；它不会写浏览器注册表或授予任何标签页权限。
3. 只导入目标浏览器对应的注册文件。Chrome 为 `HKCU\Software\Google\Chrome\NativeMessagingHosts\com.genesisai.browser`；Edge 为 `HKCU\Software\Microsoft\Edge\NativeMessagingHosts\com.genesisai.browser`。不修改浏览器策略。已有注册值应先核对后再决定是否替换。
4. 启动对应 GenesisAI 应用服务并提交任务；任务可先通过 `ask_user` 暂停，等待标签页授权。打开目标页，点击扩展连接，选择当前目标与运行，再授权当前标签页。
5. 用 `browser_tabs` 获取准确实例/标签页编号，再执行观察与动作。用户可在 popup 解除当前页、停止所有控制，也可取消浏览器的调试提示。

只读诊断命令：

```powershell
.venv\Scripts\python.exe -m genesisai.core.browser.installation diagnose `
  --root <ApplicationService.root> --extension-id pifpifeecohfhgichcighmlafhfaldid
```

诊断不会回显认证令牌。若同一扩展 ID 在 Chrome/Edge 注册了不同宿主绑定，原生入口会拒绝猜测目标根目录；须先统一材料。当前安装发现仅支持 Windows 当前用户注册，不声明 Linux/macOS 安装支持。

## 服务与协议

调用链：模型 → 已有受管工具工作进程 → 宿主 RPC `runtime.browser.execute_browser` → `ApplicationService` 拥有的 `BrowserBroker` → `127.0.0.1` 随机端口 → Native Messaging 宿主 → 扩展 → 当前已授权标签页 CDP。没有额外 Agent，也没有可从远程网页直接开启浏览器权限的接口。

Broker 的 `start(*, recover_stale=False)` 默认为拒绝覆盖端点。只有已持有应用 `HostLock` 的服务可请求恢复：检查普通独立文件、拒绝符号链接/reparse/hardlink；确认端口失活后将旧文件原样重命名保留，再以独占创建生成新端点。Windows 的端口探测不确定时核对内核 IPv4/IPv6 监听表，仍不能确认则拒绝。关闭只清理本实例端点，旧实例不会清除新服务端点。

帧为 4 字节本机字节序长度加 UTF-8 JSON。扩展到宿主最大 16 MiB，宿主到扩展最大 1 MiB；禁止重复 JSON 字段、非有限数字和不完整帧。Broker 的随机令牌只在本机宿主与服务之间使用，不发给扩展。发送锁等待与非阻塞发送共用 2 秒期限；停读对端不会无限卡住任务收尾。

授权绑定 `session_id + run_id + browser_id + tab_id + origin + grant_id`。工具不能登记或复活已结束运行，只能由服务登记当前实际目标。关闭、终态、标签页关闭、调试断开或跨来源导航都会撤销；重新连接和任务恢复均不自动恢复原标签页授权。

每个标签页串行执行。调用 ID 及完整参数双重匹配，重复调用不重发；超时、断线或动作后观察失败保留未知执行状态，不自动回放。每连接最多保存 512 个回执；超过 64 KiB 的完成结果由正式会话/图片存储保存，桥接缓存只留禁止重执行的回执。

## 工具和观察

三项工具已加入默认受信任 catalog，可通过 `discover_tools(query="browser")` 发现：

| 工具 | 范围 |
| --- | --- |
| `browser_tabs` | 仅列当前运行已获授权的标签页，不枚举用户所有浏览器页面 |
| `browser_observe` | `observe`、`screenshot`、`inspect`、`diagnostics`、`wait` |
| `browser_action` | 同来源 `navigate`、`click`、普通 `type`、`scroll`、`hover`、有限 `key`、`viewport`、`release` |

`browser_action` 声明为可能联网且有副作用，遵守只读/禁止联网约束及现有工具审批。普通网页读取工具的权限不能代替扩展明确授权。无任意 JavaScript、CDP 方法、用户给定 selector 或密码框输入接口。

观察包含实例/标签页、来源、网址、标题、时间、`page_version`、视口、滚动位置及最多 120 个元素。可交互元素优先；随后包括 dialog/main/form/section/article/标题等语义容器。元素附有编号、可访问性名称、位置、标签、有限 class/id，不采集 input value。命名隔离世界追踪 DOM 与用户输入/滚动/尺寸变化；导航事件另使旧映射失效。观察前后版本不一致会重试，仍变化则报错。

`inspect` 返回目标计算样式、最多 20 条相关规则以及最近 6 层祖先的尺寸、class/id 与白名单样式，可定位父容器溢出和固定尺寸。`diagnostics` 只返回最近 50 条时间关联事件；URL 去掉 query/fragment，网络记录仅状态、类型和失败概况，不返回头或正文。

导航必须看到主框架导航事件且新文档进入 interactive/complete；没有确认时返回执行状态未知，不把导航发送成功当作完成。其余动作执行后重新观察，回执明确不宣称整个用户任务完成。

截图为实际视口 PNG，可裁剪视口内区域；保留 CSS 坐标、DPR、像素尺寸与缩放关系。宿主 `core/browser/evidence.py` 验证图片并接入既有 ImageStore、`images` 和来源引用。视觉模型可取得真实图片内容；无视觉能力时 `visual_check=unavailable_model_without_images`，即使保存了图片也不宣称完成视觉检查。源码变化记录和宿主已加载模块变化一同进入证据，但网页实际加载修订仍标为 `unverified`，需要真实运行核对。

首版观察和目标定位限顶层文档，不保证 iframe、Shadow DOM、虚拟列表全部节点、验证码、二次验证、上传下载、浏览器内部页或企业策略限制场景。持续动画/DOM 变化可能需要等待稳定；超过元素上限有明确截断标记。

## 已执行与待执行验收

`node --test tests/browser-extension.test.mjs`：15 项通过，含动作/来源/页面版本、未知回执、回执去重、固定 ID、语义容器和祖先样式。Python 浏览器桥接及默认注册专项：31 项通过；真实本机 TCP、OS stdio、工具工作进程与来源存储均执行，浏览器端是离线替身。应用服务生命周期另有 14 项通过；截图与既有图片管线组合由主线程验证。

扩展已完成一次实际加载与授权；完整登录保持和 UI 修复仍待验收。`tests/manual/run_browser_ui_acceptance.py` 默认仅准备，必须指定新 `--attempt <id>`，工作区为 `--root/attempts/<id>/workspace`，安装绑定继续使用 `--root/state`。新尝试可使用 `--run --wait-for-login --token-budget 450000 --stop-file`：先启动页面，用户在后续授权的同一浏览器中访问 `/sign-in` 登录并打开测试页，`/account` 实际收到正确 Cookie 后才首次提交；随后在 popup 绑定当前运行与标签页并回答正式问答。已有请求使用 `--resume`，沿用 `run-budget.json` 原预算，审批和问答仍需用户处理。当前 attempt 出现 `stop.request` 时优雅退出并留存最终报告。实际浏览器版本、前后代码/图片证据、交互结果及人工介入应分别记录，不能用模拟结果替代真实验收。

2026-12-09 首轮实测：用户在 Edge 手动加载并授权测试页。真实模型成功列授权页、观察页面、检查祖先样式及切换 320×480 视口；预算停止前没有截图或源码修改。登录态在模型开始前已丢失，原因尚未证实，因此不宣称登录保持通过。原始批次、用量和人工介入记录保留，完整修复闭环继续验收。
