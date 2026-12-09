# 浏览器 UI 真实尝试审计

日期：2026-12-09。对象：`temp/ui-self-repair-20261209/attempts/ui-v3-20261209`，Session `session_19522e33ec3c41ff`、Run `run_4c70e9358a734cd0`。结论：**真实浏览器连接、标签页授权、DOM/样式观察和视口设置已发生；源码未修改，完整视觉修复验收未通过。** 本审计只读原记录，未操作浏览器/服务、未修改驱动或生产源码、未新增模型调用。

逐项序列化证据见[审计 JSON](evidence/2026-12-09-browser-ui-real-attempt.json)。以下时间为 UTC，北京时间加 8 小时；均为 2026-12-09。

## 实际执行与用量

模型为 `deepseek-flash`。有 **9 条真实 provider_request、8 份完整 usage**，已知实际 **187373 Token**；一条请求因第二次补充指令中断，没有有效 usage，保守保留 **35778 Token**。预算占用合计 **223151 / 250000**，剩余 26849，下一请求需预留 39729，准入在发送前拒绝，终态 `limit_reached`、范围封口、pending 为空。已知实际用量与未知预留分别保留，不能把预留称为供应商确认账单或把未知记为零。

Session 的 rounds=10 包含最后一次未发送的请求准备；实际请求数以 9 条 provider_request 和共享账本 requests=9 为准。12 次工具尝试如下：

| 工具 | 次数 | 实际结果 |
| --- | ---: | --- |
| ask_user | 1 | 等待授权后被补充指令替代，结果 `superseded_by_steering` |
| browser_tabs | 1 | 列出 2 个已授权的本地测试标签页 |
| discover_tools | 6 | 查询/激活工具；当时全局只读约束仍为真 |
| browser_observe | 2 | 一次 observe、一次 inspect，均为旧测试标签页 |
| read_files | 1 | 读取测试源码，无写入 |
| browser_action | 1 | viewport 设置为 320×480，返回 executed=true |

没有 editor 调用，没有 run_commands/JavaScript 语法检查，没有弹窗打开、关闭或确认点击调用。

## 浏览器和图片证据

09:49:56 的 browser_tabs 回执仅含两个 `127.0.0.1:8767` 测试页。所有实际 observe、inspect、viewport 都指向旧页 tab `2069438989`。

- 09:50:12 observe：视口 1168×728，返回真实 DOM/元素记录。
- 09:50:26 inspect：检查 `details` 弹窗及 2 层祖先样式。弹窗当时 `display:none`、visible=false、bounds 宽高均为 0；样式中的固定 width=620px、height=640px、overflow=hidden 可作为源码定位线索，**不能视为已打开弹窗并复现按钮不可达**。
- 09:50:37 viewport：返回视口 320×480，操作已执行且再次观察；没有随后打开弹窗或截图的证据。

三个浏览器结果均 `images=[]`、`visual_check=not_requested`。全部 9 条真实 provider_request 中，`image_url` 图片片段计数为 **0**；没有 screenshot 操作。此轮没有证明“模型收到截图”或“完成视觉判断”，不能用 DOM/样式观察代替图像验收。 三次回执的 `code_evidence` 也均为 `recorded_changed_files={}`、`loaded_host_changed_modules=[]`、`page_loaded_revision=unverified`，没有页面已加载新源码版本的证据。

授权期间曾误选一个非测试页面，随后关闭并撤销；该页没有模型页面观察或操作。公开审计不保存其标题、URL 或授权令牌。模型接续前主线程核对的两个有效授权均为本地测试页；09:50:37 任务结束时，两项本地授权分别以“任务已结束”正常撤销，service journal 可核对。

## 约束误判与两次补充

初始任务只要求“禁止改动工作目录外的验收驱动、基线、证据或任何用户数据”，原解析却将其提升为全局 `read_only=true`；第 1 轮模型实际上下文已经带该状态。

第一条补充虽意在说明工作区内允许修改，尾句“不表示禁止修改本工作目录”再次命中禁改解析。第 2–8 轮上下文仍为 `read_only=true`，每轮提供 16 个工具；不能把这段无法获得编辑能力简单归咎于模型未尝试执行。

第二条已事先核对解析的补充在 09:50:31 生效，第 9 轮记录变为 `read_only=false`、工具数为 19。它同时在 09:50:30 中断请求 `model_0bbb9cb188234200`，日志明确 `reason=user_steering / usage_unknown=true`，其 35778 预留没有退款。之后模型执行了一次视口设置，下一轮被总预算拒绝。两次补充和未知成本均属于本次尝试，未隐藏或另起预算重算。

## 登录状态与文件完整性

登录事实由 `served-assets.jsonl` 的响应哈希与原 `login.json` 对应的账户响应进行核对，不在报告中复制 Cookie、secret 或会话指纹正文：

| 时间 UTC | 证据 |
| --- | --- |
| 09:41:08 | 准备阶段一次签发登录态 |
| 09:41:16 | `/account` 响应与 signed_in=true 相符 |
| 09:42:53 | `/account` 已为 signed_in=false，仍在 prepare 阶段 |
| 09:44:20 | 本次 run 服务启动 |
| 09:44:28 | 模型任务开始 |
| 09:46:44 | `/account` 仍为 signed_in=false |

因此不能认定模型操作或后续修复导致登录态丢失：未登录现象早于模型运行，而且本次没有源码修复。**Cookie 丢失原因未确定**，不推测浏览器配置、重启或用户操作。登录文件当前哈希与 run 启动时记录的 `login_state_sha256_original` 一致；这是服务侧文件未重写的证据，不代表浏览器仍持有 Cookie。prepare 初始未签发状态与合法签发后的文件本来不同，不能混用两份基线。

工作区 4 个文件、original 副本及固定 fixture 逐文件均与 baseline 相同。主线程 09:57:15 的 `root-closeout-observed.json` 记录完整 protected_changes={}、workspace_changes={}；该文件是独立观察，**不是补造的 driver finish 报告**。

## 关闭与未完成项

主线程观察到 Windows 主线程的无限 `Event.wait` 在两次 TTY Ctrl+C 后仍未退出；核对测试端口确属 PID 54564 后，使用 Stop-Process 结束自建测试服务。此为本次基础设施收尾问题，独立 closeout 原件已保留；没有正常的 `finish-*.json`，不能声称驱动 finally 已完整落盘。主线程已报告服务停止，本审计没有再次清理或操作进程。

未完成项包括：打开弹窗后的窄屏复现、前后截图及模型图片输入、源码修复、修复后的 320×480 与 1280×800 复查、关闭/确认交互、JavaScript 语法检查、同一浏览器登录态保留。后续尝试需单独记录，不能追改此次结果为成功。主线程已另行安排驱动的有限等待/停止入口，以及下一次手动原生登录预检；本报告不把尚未执行的新尝试计入证据。
