# 浏览器接入与 UI 调试底座审计

更新：2026-12-09。对应事项 7 浏览器扩展及事项 8 UI 调试。结论：完整源码、安装材料、默认工具注册、应用宿主生命周期及离线验收已完成。用户已明确授权安装并验收；独立测试服务的 allowlist 和 Edge 当前用户原生宿主注册已完成，扩展加载和真实模型 UI 验收尚未完成。未读取或导出用户 Cookie。

## 架构与已实现范围

`ApplicationService` 唯一持有 `BrowserBroker`；原有受管工具工作进程通过 `runtime.browser.execute_browser` 宿主 RPC 访问。原生入口只在已注册扩展与回环 Broker 之间转发消息，不再起 Agent/调度器。用户必须在扩展 popup 选择当前实际任务及标签页，授权绑定 session/run/browser/tab/origin/grant；远程网页登录和普通网页读取授权均不能替代此授权。

三项 `@tool` 已进入默认受信任 catalog（42 → 45），真实 worker 的 `discover_tools` 可以发现并调用：`browser_tabs`、`browser_observe`、`browser_action`。动作冻结预览，遵守现有审批、执行账本、只读与禁止联网约束；不开放任意脚本、CDP、selector、密码框或上传接口。

基础动作包括观察、同来源导航、点击、普通文本输入、滚动、等待和截图；UID 补充 hover/key/viewport、语义容器、class/id、白名单样式及最近 6 层祖先的几何/样式、有限运行诊断。元素最多 120 个，交互元素优先；匹配规则最多 20 条、诊断环最多 100 条且每次返回最近 50 条。请求头、请求/响应正文和控制台参数值不采集，诊断 URL 去掉 query/fragment。

观察版本在隔离世界中跟踪 DOM 和用户输入/滚动/尺寸变化，同时绑定主框架导航代次。动作再次核对版本与授权；导航须观察到实际主框架导航及新文档就绪。动作后观察失败、超时、断连均不冒充完成；回执按 ID+参数去重且不自动重放。512 个回执上限及大结果收缩避免长期保存无界截图副本。

截图通过真实 PNG 校验、尺寸/DPR/视口裁剪验证后进入既有 ImageStore 和模型 `images` 通道。无视觉模型明确返回不可用状态，保留图片资产不等于视觉验收。来源引用、当前源码变更与宿主已加载模块变化进入观察证据；网页实际加载代码修订明确保留 `unverified`，不把磁盘修改或构建成功当作网页已经更新。

## 审查中修复的边界

1. 原型 `Remote.request` 与宿主 RPC 内部方法同名，改窄接口 `execute_browser`，真实 worker 链路验证。
2. 图片关闭或无截图时的显式 `images=[]` 原被普通内容校验拒绝，由主线程修复 ToolRuntime 并补真实 worker 检查；非空图片仍严格验证。
3. 安装材料生成原型曾直接启用扩展身份，改为只生成材料；`activate` 单独执行且明确写入服务根 allowlist。
4. 端点独占创建原会阻止异常退出恢复。现在仅已取得 HostLock 的 service 传 `recover_stale=True`，验证普通独立文件、无 reparse/hardlink、无活动监听后原样重命名保留旧端点，再独占创建。Windows 实测关闭回环端口探测可能返回 10035，不能作为失活证据；进一步读取 IPv4/IPv6 内核监听表。未知格式和活动实例一律保留拒绝。
5. ToolService 原型会自动登记未知运行，改成只核验服务登记；旧任务上下文不能复活授权。经过 service 校验的显式恢复可重新登记，但仍需用户重新授权标签页。
6. 发送改为非阻塞 socket + select，锁等待和发送共用 2 秒期限；停读对端触发 shutdown 并释放写锁，不留下无期限持锁线程。读侧没有空闲超时，正常闲置连接不因此断线。
7. 关闭先设 closing 并清空任务；晚到 grant/连接登记不能复活。应用事件回调在 service condition 内同时核验 Broker 对象身份与 closing，关闭置空同一引用；HostLock 释放后旧连接不再写日志。
8. 当前扩展 ID 在多个浏览器注册了不同绑定时拒绝猜测根目录。固定公钥仅用于稳定开发 ID，不冒充代码签名。

## 源码与入口清单

| 范围 | 文件 |
| --- | --- |
| MV3 扩展 | `src/genesisai/app/assets/browser_extension/{manifest.json,identity.json,background.mjs,engine.mjs,receipts.mjs,popup.html,popup.css,popup.mjs,README.md}` |
| Python 底座 | `src/genesisai/core/browser/{__init__.py,protocol.py,broker.py,native_host.py,installation.py,tool_service.py,contracts.py}` |
| 图片/版本证据（主线程） | `src/genesisai/core/browser/evidence.py`、`core/tools/tool_runtime.py` 的显式空图片支持 |
| 默认工具目录 | `core/extensions/tools/catalog.py` 及 `kernel/{browser_tabs,browser_observe,browser_action}/tool.py` |
| 应用生命周期 | `src/genesisai/app/browser_runtime.py` 与 `app/service.py` 的初始化、当前真实 run/goal 登记、终态撤权、关闭回调护栏 |
| 包入口/资源（主线程） | `pyproject.toml`：`genesisai-browser-host = genesisai.core.browser.native_host:main`、浏览器资源打包 |
| 自动检查 | `tests/test_browser_bridge.py`、`tests/browser-extension.test.mjs`、`tests/test_browser_evidence.py`、`tests/test_browser_service.py`、`tests/test_tool_registry.py` |
| 独立真实验收驱动（主线程） | `tests/manual/run_browser_ui_acceptance.py`、`tests/manual/browser_ui_fixture/` |

上述 core 相对路径均位于 `src/genesisai/` 内。没有另建后端连接系统，没有删除用户数据或覆盖现有浏览器注册。

## 已执行证据

| 检查 | 结果与证据 | 能证明什么 |
| --- | --- | --- |
| Python 桥接 + 默认工具目录 | **31 passed，14.21 秒**；`temp/browser-final-20261209-f.xml` | 真实回环 TCP、OS stdio、认证、会话/run 精确授权、未知回执不重放、默认 discover_tools、真实工具 worker 与来源存储、失活端点恢复、停读发送期限、关闭门闩和路由约束；浏览器端为离线替身 |
| JavaScript 引擎/回执 | **15 passed**；`node --test tests/browser-extension.test.mjs` | 来源/版本/动作拒绝、密码边界、导航就绪、动作后失败、大回执去重、固定 ID、容器优先顺序、祖先溢出检查；CDP 为离线替身 |
| 服务生命周期 | **14 passed，18.91 秒**；`temp/browser-service-final.xml` | HostLock、部分启动失败、实际 run/goal、终态撤权、明确恢复、旧端点保留、晚到 callback、关闭与新实例隔离 |
| 截图 + ToolRuntime + 既有图片管线 | 主线程 **46 passed，66.88 秒**；`temp/browser-images-root-final.xml` | 13 项截图专项含真实 worker→宿主 ImageStore→可解析 data URL、PNG/裁剪校验和无视觉空 images；与其他用例重叠，不加总为独立总数 |
| 语法 | Python compileall；background/popup 的 node --check 通过 | 本次 Python/JS 源码无语法错误 |

测试命令使用独立 `--basetemp=temp/browser-final-20261209-f`。默认工具沙箱禁止回环连接（Windows 10013），本机 TCP/stdio 检查经批准在宿主权限下执行，测试夹具只允许准确本机端口，不接外网。早期失败保留在 temp 的前序 XML：10035 失活探测判定已按上文修复；停读测试初版用 socketpair 触发仓库禁网夹具，改成只允许准确回环端点后通过。没有把失败删去或当成通过。

## 可审阅的最终安装范围

- 源码：`E:\PROJECT\GenesisAI\src\genesisai\app\assets\browser_extension`。
- 扩展 ID：`pifpifeecohfhgichcighmlafhfaldid`；manifest 公钥和 `identity.json` 摘要可以离线复核。
- Native 入口：`E:\PROJECT\GenesisAI\.venv\Scripts\genesisai-browser-host.exe`（已由主线程本地 editable 安装生成）。
- 安装材料：`E:\PROJECT\GenesisAI\temp\browser-install-review-20261209\{com.genesisai.browser.json,bridge.json,edge-native-host.reg,chrome-native-host.reg}`。
- 独立应用服务根：`E:\PROJECT\GenesisAI\temp\ui-self-repair-20261209\state`；新验收工作区使用同根 `attempts/<attempt>/workspace`，安装绑定的 state 不变；原同根 `workspace`、`baseline.json` 和 dry-run 记录保留，不覆盖、不删除，不使用用户正式历史目录。
- 当前计划浏览器：Edge；只导入 Edge 的当前用户 NativeMessagingHosts 注册，不修改 Policies，不导入 Chrome 注册文件。
- 首轮标签授权：`http://127.0.0.1:8767/` 本地测试页，以及 popup 中显示的该次真实任务/run；不授予所有页面或后台自动重新授权。
- 三项权限及用途：`activeTab` 读取用户当前页供确认；`debugger` 对明确授权页实施有限 CDP 观察/动作，浏览器会显示调试提示；`nativeMessaging` 接入准确本机宿主。`activeTab` 不构成 debugger 自身的权限限制，独立 grant 校验始终必需。

准备材料和 Python launcher 均已生成；本审计初稿时 **activate、扩展加载、注册表导入及该标签页授权均尚未执行**。安装操作需取得当次明确授权，再通过浏览器界面完成；该确认要求不等同于必须由用户手动接管。2026-12-09 用户已明确回复“允许安装并验收”，后续实际结果另行记录。

## 仍需真实验收

1. 记录实际 Edge 版本，完成可见扩展安装/ID核验、Native Messaging 连接、精确 run/tab 授权与手动停止。
2. 运行实际登录态读取→搜索输入→点击→结果读回，验证会话保留；本地测试账号只证明该测试页会话，不能宣称已覆盖其他网站。
3. 执行真实模型 UI 窄屏修复：截图复现、检查元素与祖先、源码定位修改、相同视口重现、宽屏回归、真实图片及代码修订证据。主线程已在普通浏览器预检 320×480 下弹窗溢出，但这不是 GenesisAI 自主完成修复的证据。
4. 实测页面跳转、手动干预、用户停止、断线、版本过期和重连；确认未知动作不重放。
5. 明确 iframe/Shadow DOM/复杂虚拟列表、持续动画、验证码/二次验证、上传下载及非 Windows 安装仍在首版边界外。无视觉模型只能完成非视觉部分，视觉结果须如实标记不可用。

完整安装步骤、权限说明及官方文档链接见[扩展 README](../src/genesisai/app/assets/browser_extension/README.md)。

## 主协作者独立复核及安装状态

已逐段复核预算接口、服务接线、截图校验、安装清单、标签授权和有界发送。网页将当前会话用量与包含子任务的已确认用量、未知预留、历史基线分开显示；缺少数据时显示未记录，不把预留当实际费用。前端现有 6 项与调度 3 项回归通过。

本地 editable 安装首次使用过旧的 setuptools 65.5.0，无法处理仓库现有许可证表达式；第二次构建隔离下载被沙箱网络限制。随后在批准的宿主权限下使用仓库已声明的 `setuptools>=77.0.3` 构建隔离并成功安装，生成原生宿主入口。没有降低许可证要求或修改模型配置。

用户回复“允许安装并验收”后，已执行准确材料目录的 `activate`，并导入 Edge 的单一 HKCU 注册文件。导入前已只读确认目标注册项不存在，未覆盖现有绑定；Chrome 注册未导入。扩展尚未加载，页面授权尚未发生。

自动审批拒绝整个现有 Edge 窗口截图，理由是可能暴露其他现有标签页。随后尝试仅打开扩展管理标签页，浏览器 URL 策略明确禁止 `edge://extensions/`，并禁止通过其他界面或间接方式规避。已停止自动安装；该步骤需要用户手动加载准确源码目录，之后才可继续测试页授权和真实验收。这是浏览器工具限制，不是产品离线测试通过的替代证据。

后续[真实 UI 验收驱动加固审计](2026-12-09-browser-ui-driver-audit.md)已通过 12 项离线回归，覆盖一次性登录、防重复任务、显式恢复、范围限制、证据保存和异常清理；真实扩展与模型视觉验收仍未完成。
