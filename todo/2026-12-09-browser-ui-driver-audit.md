# 浏览器 UI 验收驱动加固审计

状态：驱动与离线流程已验证，真实模型 UI 修复仍未验证。本轮没有调用付费模型，没有操作浏览器，也没有宣称截图或 HTTP 响应等于模型视觉验收。

## 准备入口与保留范围

在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe tests/manual/run_browser_ui_acceptance.py `
  --root E:\PROJECT\GenesisAI\temp\ui-self-repair-20261209 `
  --attempt ui-v2-20261209
```

默认仅准备，页面为 `http://127.0.0.1:8767/`，独立的一次登录按钮为 `http://127.0.0.1:8767/sign-in`，应用 Web 服务为 `http://127.0.0.1:8768/`。服务认证令牌仅保存在 `root/state/service/token`，日志显示路径，不打印令牌或模型密钥。

安装绑定继续指向 `E:\PROJECT\GenesisAI\temp\ui-self-repair-20261209\state`。新工作区为 `E:\PROJECT\GenesisAI\temp\ui-self-repair-20261209\attempts\ui-v2-20261209\workspace`。原同根 `workspace`、`baseline.json`、`launch.json` 与 dry-run 数据均保留，未移动、覆盖或删除。本轮未创建该最终 attempt，待主线程审核冻结后准备。

在同一测试浏览器的 `/sign-in` 点击按钮签发一次随机 HttpOnly 会话 Cookie，回到首页。首页和普通刷新不设置 Cookie；登录状态丢失会真实显示未登录。准备服务停止后，以相同参数加 `--run` 才首次提交模型任务。已经存在首次请求回执时，必须使用 `--resume`；待审批和待回答仅重新连接，仍需人明确处理。

首次任务使用 attempt 固定请求编号防止重复发送。每次显式恢复使用独立启动编号，并保存实际回执；这避免旧恢复请求已入队但会话版本尚未推进时，反复复用 interrupted 回执而无法前进。恢复继续走正式 Runner，不自动重放未知副作用。

## 证据与权限边界

- 每个 attempt 保存模板原件副本、基线摘要、验收清单、保护摘要；驱动、固定 fixture、原件副本、清单和摘要文件在启动与结束分别核对。旧 attempt 不随代码更新静默升级；初次运行前工作区必须与基线一致，模型运行后的工作区差异单独列出。
- 摘要遍历使用 `os.walk`，显式剪枝符号链接与 Windows reparse/junction，多硬链接文件也不读取。受保护摘要只覆盖列明文件，并非全磁盘完整性证明。
- 准备、首次执行、显式恢复各自留存独立 launch/finish 报告，记录实际回执、运行 ID、会话状态、用量和绑定模型的 provider/model/image_capability。登录记录只报告文件摘要，不输出随机 Cookie。
- 验收专用 `ApplicationService._bind` 接缝复用正式组装后，强制 `host_access=False`，文件工具 roots/output/workspace 限定为该 attempt 工作区。auto 只免常规写入确认，不构成 OS 沙箱；任意命令仍需审计。未设置会阻断浏览器动作的全局 no_network 约束。
- `served-assets.jsonl` 只是返回字节的旁证。真实加载修订需核对导航、page_version、DOM/祖先计算样式和截图；核心 `page_loaded_revision='unverified'` 未改动。
- 图片是否进入请求，需核对 `provider_request` 的脱敏 image_url 载荷、同 model_call_id 的响应及观察 image_ref。驱动区分请求构造与匹配响应，二者也不能单独证明服务端成功收图或模型视觉判断。最终 UI 标记始终是 `unverified`。
- `ExitStack` 保证后续初始化或清理失败时仍关闭其余资源。页面 handler 有 2 秒 socket 超时并在关闭时等待结束；服务关闭释放 BrowserBroker 与 HostLock。证据读取异常独立记录，不覆盖最初异常，不阻断最终报告落盘尝试。

## 实际验证

最终命令：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_browser_ui_acceptance_driver.py -q --junitxml=temp/browser-ui-driver.xml
node --check tests/manual/browser_ui_fixture/app.js
```

最终结果：**12 passed，12.67 秒**；JavaScript 语法检查通过。JUnit 留于 `temp/browser-ui-driver.xml`。

覆盖真实回环 HTTP + FakeModel 的准备、随机登录与再次签发拒绝、首次提交、等待问答、重连回答、完成后重连、防重复首发、实际模型能力记录、文件权限接缝、原始目录保留、基线篡改检测、缺失登录/回执不调用模型、HTTP 初始化/运行/close 故障清理、HostLock 可重取、实际 Windows junction/硬链接剪枝、证据异常保留最初异常、空闲请求退出及同 revision 的中断恢复回执。图片请求证据测试使用合成日志，不属于真实模型收图验收。

过程失败如实保留：第一次误用系统 Python，因未安装仓库包而收集失败；切换仓库 `.venv` 后，沙箱回环连接出现 WinError 10013，7 项通过、1 项失败。在只允许回环且禁止外网的测试夹具下，沙箱外复测 8 项通过。新增符号链接测试遇 WinError 1314，改为当前 Windows 无需该特权的真实 junction 创建，随后 11 项通过。独立审查发现恢复回执活性问题，修复并加用例后最终 12 项通过。没有把这些基础设施或夹具失败算成产品通过。

## 尚未完成

真实扩展加载、准确标签页授权、真实模型前后截图及交互验收仍待完成。主线程记录：Edge 本机桥接和允许列表安装已获用户授权并完成；扩展管理页面自动打开被 URL 政策拒绝，现有 Edge 全窗截图被自动审查拒绝，因此后续由用户手动加载扩展。本驱动加固没有绕过上述限制。
