# fishpet：DeepSeek Harness 装配建议

记录日期：2026-12-09。本文依据本机 `E:\PROJECT\deepseek-harness-master` 源码编写，其根 `package.json` 标记为 `0.2.2-alpha.2`；GenesisAI 桌宠原件位于本备份的 `snapshot/`。这是一份待实施的装配设计，本轮没有修改 Harness、安装桥接插件或验证真实 Harness 会话联动。

上游入口：[DeepSeek Harness 官方仓库](https://github.com/deepseek-ai/deepseek-harness)。上游接口会变化，实施时以实际安装版本的 SDK、协议类型和配置说明重新核对，不能直接把本地版本的事件字段套用到其他版本。

## 1. 建议的装配方式

首选 **Python SDK 宿主 + 桌宠适配器 + 独立 Qt 窗口进程**。桌宠只接收会话状态和供用户阅读的文本；模型调用、工具执行、会话持久化、审批与取消仍由 Harness 负责。

```text
Python 应用
  ├─ DeepSeekHarness → dsh --profile sdk → 模型、工具、会话
  └─ 展示适配器 → DesktopPet → multiprocessing Pipe → Qt 桌宠
       ↑ Session.run(on_notification=...) / RunResult / 原有交互处理器
```

该路线可以直接复用现有 Python 桌宠实现。它适合由 Python SDK 发起任务的新入口；它不会自动连接或接管一个已经运行的 Harness Desktop/Web 实例。若要给现有 Desktop/Web 增加桌宠，采用第 5 节的 Cordis 插件路线。

桌宠本身不需要模型 API Key，不应新增一套模型客户端。现有环境变量和 Harness 凭据配置由原运行时继续使用。

## 2. 可以复用的内容与必要调整

| 内容 | 备份位置 | 装配用途 |
| --- | --- | --- |
| 进程控制 | `snapshot/src/genesisai/app/desktop_pet.py` | `show()`、`toggle()`、`update(status)`、`say(text)`、`close()` |
| Qt 窗口、气泡及解码 | `snapshot/src/genesisai/app/pet_window.py` | 透明动画、拖动、点击、右键关闭、逐字气泡 |
| 动画策略 | `snapshot/src/genesisai/app/pet_policy.py` | 按动画池、时间、季节及节日选择动作 |
| 动画、字体与来源说明 | `snapshot/src/genesisai/app/assets/pet/` | 保留整个目录及原文件名；当前策略要求 106 条动画规则 |
| 原宿主接线参考 | `snapshot/src/genesisai/app/cli.py` | 原有状态、最终回复、开关及退出清理接入方式 |
| 原测试 | `snapshot/tests/test_desktop_pet.py`、`test_pet_policy.py`、`test_pet_platform.py`、`test_pet_video.py` | 复用行为用例，按新包名和宿主入口调整导入 |

现有代码的内部导入使用 `genesisai.app.*`，素材路径相对于模块文件查找。仅复制三个 `.py` 文件或仅复制 WebM 都不足以装配。原样恢复时保持 `snapshot/src` 的目录结构；正式移植时可整理成专用 `fishpet` Python 包，并同步修改内部导入、依赖错误提示和素材定位，保留备份原件不动。

原始协议只有三个消息：`{"type":"status","status":"running"}`、`{"type":"say","text":"回复正文"}`、`{"type":"close"}`。窗口每 80 ms 读取 Pipe；`say()` 的文本最终截取至 300 个字符再附省略号。该 Pipe 是 Python `multiprocessing` 的对象通信，不能让 Node 直接按 JSON 文本写入。

当前气泡使用约 36 ms 的逐字显示间隔。原 GenesisAI 宿主传入任务结果中的 `answer`，不是模型 token 流。首版保持这项行为：任务结束后发送 `RunResult.final_response`，运行期间只展示简短状态。每个 token 都重新调用 `say()` 会反复重置气泡，不建议这样接入。

## 3. Python SDK 的真实接入点与状态映射

本地公开接口位于 `python/sdk/src/deepseek_harness/api.py`。可用 `DeepSeekHarness.start_session()` 获取 `Session`，再调用 `Session.run(input, on_notification=...)`。回调收到 `Notification(method, payload)`；完成后得到 `RunResult`，其中有 `session_id`、`final_response`、`finish_reason`、`events`、`notifications`。

SDK 的 `session.status` 仅有 `idle` 与 `running`，没有 `awaiting_input` 或 `awaiting_confirmation`。后两种展示状态必须来自应用实际处理的提问或审批，不应从某条工具名称或模型措辞猜测。

| Harness 信号或结果 | 桌宠状态/动作 | 判定约束 |
| --- | --- | --- |
| 本次提交任务，或根会话 `session.status` 为 `running` | `update("running")` | `payload.sessionId` 必须匹配当前选中的根会话 |
| `on_user_question(request, cancelled)` 进入，等待真人回答 | `update("awaiting_input")` | 包装已有问答处理器；回答、取消或异常后撤销等待状态 |
| 已启用客户端审批且收到 `approval/request` | `update("awaiting_confirmation")` | 包装真正的审批处理链；仅展示，不产生批准决定 |
| 根会话出现 `session.event` | 检查 `payload.event.type` | `assistant/message` 与 `turn/end` 属于日志事件，不是独立 JSON-RPC 方法 |
| 本次 `RunResult.finish_reason == "completed"` | `update("completed")`，再 `say(final_response)` | 使用本次输入完成结果；`idle` 本身不等于任务成功 |
| `finish_reason == "error"` | `update("failed")` | 气泡展示适合用户阅读的摘要，完整异常留在原宿主 |
| `finish_reason == "max-tokens"` | `update("limit_reached")` | 表示输出额度触顶；不能按完成庆祝 |
| `finish_reason == "blocked"` | `update("partial")` 并说明受阻 | 当前没有独立 `blocked` 动画状态；不要误报成功 |
| `finish_reason == "aborted"` | 检查 `turn/end.data.reason.reason.kind` | `user` 可显示 `cancelled`；父任务、卸载或 hook 导致的中止显示 `interrupted` 并保留原因 |
| `finish_reason == "interrupted"` | `update("interrupted")` | 本地类型说明它也可能是恢复历史时补写的中断收尾，不能当作实时用户取消 |
| 返回 `None`、其他扩展结果或 `forked` | 不推断成功；显示中性说明并保留原值 | `TurnEndReasonMap` 可由插件扩展；`forked` 是分叉种子标记 |
| 桌宠窗口被用户关闭 | 停止推送，Harness 继续运行 | 用户再次显式打开时同步最新状态 |

原状态集还包括 `idle`。`partial` 和 `cancelled` 当前只有文字状态，没有专门的 `STATUS_CLIPS` 动画映射；若产品需要独立动作，再显式添加并补测试。

### 活动边界与并发

1. 首版只跟随一个用户选定的根会话。SDK 回调也会包含已知子代理的通知；所有根会话展示均先按 `sessionId` 过滤。不要让子代理的完成或回复覆盖主任务。
2. 以 `Session.run()` 的返回结果结算一次输入。目标任务可以跨多个自动轮次；不能看到第一个 `turn/end` 或 `idle` 就宣布整个目标完成。命令还可能通过 `session.query.completed` 完成，沿用 SDK 对该生命周期的处理。
3. 多个并发输入若需要聚合显示，先定义当前会话、活动计数、等待问题数和展示优先级。建议待审批优先于待回答，待回答优先于普通运行；全部活动退出后才展示最终结果，避免状态相互覆盖。
4. SDK 的通知回调应只解析必要字段并入队，不能等待 Qt、启动窗口、播放视频或调用模型。展示适配器用一个串行控制线程执行 `DesktopPet` 方法，避免多个问答线程同时写同一 Pipe。
5. 给展示队列设容量，合并重复运行状态。桌宠启动或展示失败由适配器记录并停止桌宠功能，不让展示异常逃逸到 `on_notification`；本地 SDK 明确会将观察回调异常传播给 `run()`，而已经开始的运行时任务不会因此回滚。

### 问答与审批

`DeepSeekHarnessConfig.on_user_question` 对应 SDK 的 `user-question/ask`，处理器会收到取消信号。应在已有人工交互处理器外围增加状态展示，保留原有答案校验、取消与错误处理。没有实际答案时不能用空答案或默认选择推进任务。

只有配置 `approval_requests=True` 后，`HarnessClient.next_request()` 才承担 SDK 客户端审批；它必须与阻塞中的 `run()` 并行消费。若应用原先使用运行时应答链，单为桌宠显示而开启此选项会改变审批归属，不应这样做。桌宠右键菜单和鼠标点击继续只用于桌宠交互，不映射为授权、拒绝或模型输入。

## 4. 安装、启动与退出

桌宠沿用 GenesisAI 的 Python 3.11+ 基线，直接依赖为 `PySide6-Essentials>=6.10,<7`、`lunardate>=0.3,<1`、`imageio-ffmpeg>=0.6,<1`。本包的 `requirements-pet.txt` 和 `run_pet.py` 用于独立桌宠展示；独立展示不等于 Harness 已经完成接线。

Harness 的 SDK 及运行时另行准备。当前本地 SDK 工程声明 `deepseek-harness-runtime-bin==0.0.0.dev0`，这是源码开发版本声明，不能据此假设 PyPI 有可安装发行包。使用与目标 Harness 对齐的 SDK/runtime 发行版本，或按照该仓库的本地 SDK/runtime 构建说明准备。源码应用通过支持的 `dsh` profile 启动，不自行调用内部包 bin 绕过 profile。

Python SDK 每次启动必须提供 `dsh_home` 或非空 `DSH_HOME`。首轮联调选独立目录与独立会话 ID，工作区也显式传入。已存在会话需要沿用原 home 并调用 `resume_session(saved_session_id)`；这属于 Harness 的会话恢复，桌宠不另存第二份任务或会话状态。

Windows 宿主使用 `if __name__ == "__main__":` 保护入口，并按打包方式处理 `multiprocessing.freeze_support()`。现有 `DesktopPet.show()` 采用 `spawn`，等待子进程就绪最多 20 秒；原 `close()` 会发送道别请求、等待最多 6 秒，再终止仍未退出的桌宠进程。关闭流程应由宿主 `finally` 管理，并检查桌宠的 FFmpeg 子进程也已退出。

Linux 需要真实图形桌面和 Qt 显示库。当前实现对 Wayland 默认使用 `xcb`/XWayland，但保留用户显式设置的 `QT_QPA_PLATFORM`。纯 SSH/无图形会话时应关闭桌宠，Harness 的 CLI/服务仍能运行。若 Harness 部署在远程服务器，桌宠应运行在用户本机，经单独设计的、已认证的展示通道接收状态；本备份没有实现远程通道。

窗口关闭、异常退出和宿主退出应分别处理：关闭鱼不会取消正在运行的任务；宿主退出负责关闭自己拥有的桌宠进程；断线后不自动重发模型请求或工具调用。禁止通过进程名批量结束其他用户桌宠或 Harness 进程。

## 5. 已有 Desktop/Web 的接入路线

本地 Harness Desktop 是 Electron 应用，其 Desktop Host 使用 `dsh` profile 运行 Web 应用。Python SDK 会启动自己的运行时，不能把额外启动的 SDK 进程当成现有 Desktop 会话的观察端。

如果目标是现有 Desktop/Web，建议新增一个外部 Cordis 插件，在当前运行时订阅 `agent/status`、`session/event`、`agent/error`，再将选中会话的展示事件发送给本机 Python 旁车。通过 `ctx.on()` 注册监听并随插件卸载释放，进程和通道清理绑定插件生命周期；保持 `agent-loop` 不变。多个 agent 的过滤、当前会话选择与交互提示必须有明确来源。

具体实现前查看目标版本的子进程服务和宿主生命周期接口。不要假定私有 `SdkServer` 实例可被其他插件复用，也不要从 Web DOM 或终端 ANSI 文本反推会话状态。

Node 到 Python 建议采用独立的 UTF-8 JSONL stdin/stdout 展示协议。这是**待新增协议**，不是现有功能。至少定义版本、`ready`、`status`、`say`、`close`、错误与正常退出事件；校验字段、行长和会话身份，stdout 仅放协议数据，诊断写 stderr。Python 旁车在自身进程内持有 `DesktopPet`，再通过现有 Pipe 控制 Qt 子进程。

插件使用选定 profile 的外部 bundle/patch 安装，不改默认工具声明，不把“宠物控制”做成每轮模型可调用工具。只发送状态和简短可展示正文，避免复制完整请求、工具参数、凭据与原始日志到气泡通道。若未来选择 Electron 原生透明窗口，应另行重写展示层并验证透明 WebM、置顶与拖动；不能宣称现有 PySide6 窗口可直接嵌入 Electron。

## 6. 实施顺序与验收

1. 先验证本备份的哈希与独立桌宠展示，确认动画、字体、透明背景、拖动、点击及退出正常。
2. 选择 SDK 新入口或已有 Desktop/Web 插件其中一条路线，固定目标 Harness 版本、当前会话选择方式与进程所有者。
3. 实现纯状态归并器和有界展示队列，用录制或合成通知测试运行、结束、失败、取消、等待问题和审批，无需模型调用。
4. 检查交错子代理/并发输入不覆盖根会话；检查普通命令、计划审阅、目标多轮活动与未知结束原因不会误报完成。
5. 检查桌宠依赖缺失、窗口主动关闭、管道断开、动画解码错误、SDK 回调失败隔离与宿主退出，确保任务与权限逻辑保持正确，所有自有进程退出。
6. 在实际 Windows 桌面做视觉验证；需要 Linux 时再验证 X11/Wayland 和无桌面禁用路径。Qt offscreen 用例只能验证程序行为，不能替代置顶、透明和拖动的桌面验收。
7. 最后用一个低成本真实 Harness 任务验证接线；明确记录模型请求数量，确认打开、闲置和关闭桌宠均不触发额外模型调用。

打包时参考 [Qt for Python 官方部署说明](https://doc.qt.io/qtforpython-6/deployment/index.html)，单独验证资源定位、FFmpeg 可执行文件、Qt 插件与多进程入口。动画体积较大，建议把桌宠作为可选组件交付；依赖版本范围来自备份时项目配置，不等于已锁定全部依赖的可复现发行环境。

## 7. 许可与源码依据

备份同时保留了 GenesisAI 根 `LICENSE`、商业使用说明及素材自己的许可/来源文件。装配时按代码、动画、字体分别保留原声明；不要因 Harness 使用 MIT 就把复制进去的全部内容重新标成 MIT。具体授权以备份中的原文为准。

本次接入建议核对的本地源码入口如下，路径均相对于 `E:\PROJECT\deepseek-harness-master`：

| 入口 | 核对内容 |
| --- | --- |
| `AGENTS.md`、`docs/architecture.md` | 插件扩展、profile 启动、Desktop Host 与 SDK 应用关系 |
| `package.json` | 本地根版本 `0.2.2-alpha.2` |
| `python/sdk/README.zh.md`、`python/sdk/pyproject.toml` | SDK 安装/开发版本、显式 home、进程与审批生命周期 |
| `python/sdk/src/deepseek_harness/api.py` | `DeepSeekHarness`、`Session.run`、`RunResult` 与完成边界 |
| `python/sdk/src/deepseek_harness/client.py`、`models.py` | 通知订阅、客户端请求、问答回调与数据字段 |
| `packages/sdk/protocol/src/types.ts` | `session.status`、`session.event`、子代理及命令完成通知 |
| `packages/sdk/server/src/server.ts`、`user-questions.ts` | Cordis 事件到 SDK 协议的实际桥接 |
| `packages/core/agent/src/runtime-types.ts`、`packages/core/session/src/types.ts` | agent 状态与 `TurnEndReasonMap` |

上述 Harness 源码未复制进 `fishpet`，本包备份的是 GenesisAI 桌宠。实施时保留自己的适配器测试与目标 Harness 版本记录，再更新本建议中的待实施状态。
