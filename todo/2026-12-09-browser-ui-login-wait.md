# UI 验收同浏览器登录与退出协议修复

状态：驱动修改和离线回归完成，等待新尝试的真实模型验收。本批未调用真实模型或浏览器，未创建新验收 attempt，未修改旧尝试、旧会话或旧预算。

## 首轮事实与修复范围

主线程实测发现，旧任务提示中的“禁止改动工作目录外的验收驱动、基线、证据或任何用户数据”被既有路径约束解析器按歧义全局只读处理，导致编辑和浏览器动作能力被过滤；人工补充中“不表示禁止修改”的措辞也触发该问题。旧真实尝试及人工介入保留，不能算自动修复闭环成功。

本批只将验收提示改为明确的正向范围：“请修改本工作区内的源码并执行本地浏览器操作，其余文件保持原样”。专项测试用实际 `TaskProtocolSelector` 验证 `read_only=False`、`network_forbidden=False`，并验证 editor/browser_action 能通过约束筛选。验收宿主仍在正式绑定后强制 `access.host_access=False` 和当前工作区 roots/output/workspace；并未放开工作区外写入，也未宣称修好了全部自然语言路径约束歧义。

主线程记录旧 Windows 进程在无限 `threading.Event().wait()` 下无法被 Ctrl+C 唤醒，随后核对精确命令和端口归属后停止旧进程。旧 attempt 的 `root-closeout-observed.json` 是主线程只读观测，不冒充驱动正常退出报告；旧预算封口、源码未变和受保护文件未变的观测保留。

## 新尝试命令

在仓库根目录执行，以下使用新的独立 attempt；已有同名尝试不覆盖：

```powershell
.\.venv\Scripts\python.exe tests/manual/run_browser_ui_acceptance.py `
  --root E:\PROJECT\GenesisAI\temp\ui-self-repair-20261209 `
  --attempt ui-v4-20261209 `
  --run --wait-for-login --token-budget 450000 --stop-file
```

本地页面为 `http://127.0.0.1:8767/`，登录按钮为 `/sign-in`，应用服务为 `http://127.0.0.1:8768/`。工作区是 `root/attempts/ui-v4-20261209/workspace`；安装绑定仍使用 `root/state`。

1. 页面和服务先启动，打印并独立保存 `launch-*.json`，阶段为 `waiting_for_login`，尚未提交模型任务。
2. 用户在后续授权标签页的同一原生浏览器中打开 `/sign-in`，点击登录，再点击“打开测试页”。仅发出 Set-Cookie 不触发提交；测试页 `/account` 实际携带正确 Cookie 回读成功才触发首次请求。报告保存回读时间与会话指纹，不保存 Cookie 正文。
3. 用户在同一浏览器的扩展 popup 绑定当前运行与测试标签页，并回答正式问答。首次任务固定 request_id 防止重复发送；实际受理后另存 `phase-*.json`。退出后写 `finish-*.json`，核对登录、预算和受保护源文件的原始/结束摘要。

默认 `--run` 没有已签发登录态仍拒绝，保留独立准备流程。`--wait-for-login` 只能与 `--run` 组合；等待过程中不会调用模型。它确认该浏览器已经保存 Cookie，不代表后续登录保持或 UI 修复验收通过。

## 预算与退出

显式 `--token-budget 450000` 只接受首次 `--run`。首次预算独立保存为当前 attempt 的 `run-budget.json`，旧记录不覆盖；恢复时拒绝 `--token-budget` 参数，读取同一额度组装运行时并沿用原共享预算 scope。新尝试不会修改旧 250000 预算或重新打开其已封口 scope。

主等待和登录等待均使用有限 0.2 秒等待，Windows Ctrl+C 可进入正常清理。启用 `--stop-file` 后，也可在固定的当前 attempt 目录创建哨兵：

```powershell
New-Item -ItemType File -Path E:\PROJECT\GenesisAI\temp\ui-self-repair-20261209\attempts\ui-v4-20261209\stop.request
```

哨兵存在时启动会在宿主初始化前退出，登录等待期间出现哨兵也不会首发任务。文件保留，后续不会静默删除它再启动。退出走原 `ExitStack`，关闭 HTTP、BrowserBroker 和宿主锁，并生成最终报告；正在执行的任务遵守既有宿主关闭协议。

## 验证记录

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_browser_ui_acceptance_driver.py -q --junitxml=temp/browser-ui-driver-login-wait.xml
```

最终 **16 passed，18.97 秒**：原 12 项回归继续通过；新增真实路由范围断言、登录等待/正确 Cookie 回读后单次提交、450000 首发→等待问答→重启回答额度与 scope 不变、登录前/启动前哨兵阻止提交，以及真实 CLI 子进程收到 stop.request 后正常退出并释放 HostLock。登录回读门槛加严前一轮 16 项也通过（18.61 秒）。全部使用 FakeModel 或无模型准备态，仅本机 HTTP，无付费请求或浏览器操作。

独立代理只读复核无实质阻塞。上述 16 项后，主协作者仅将任务 URL 与工作目录改成换行分隔，避免 URL 提取把后续中文说明一并吞入。按真实解析器核对准确 URL 和可写范围，并重跑对应路由案例，1 passed、1.74 秒（`temp/browser-ui-prompt-root.xml`）；它是原 16 项中的重复专项，不另加总。定向 `git diff --check` 通过，最终驱动 SHA256 为 `2ec71289f878d52ee95a2e300473b5744512603bafd107e8621614bfb29ed417`。完整登录保持、截图前后对照和源码修复闭环仍标为未验证。
