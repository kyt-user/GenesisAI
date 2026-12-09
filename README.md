# GenesisAI

GenesisAI 是以编程与工具执行为核心能力的通用任务智能体，通过 CLI 或连接单用户运行服务的网页，在持续 Session 中完成用户目标。它可以按需编写和运行程序来统计数据、转换资料、生成文件、执行自动化，也保留软件开发、公开网络研究、Skills 和基础办公文档能力。语言与工具依据任务要求和本机实际环境选择，例如使用 Python 或已安装的 MATLAB 进行统计，并核对结果、交付产物。应用管理的 SQLite 历史库、任务状态与项目知识支持连续工作，无需外部数据库服务。

能力按实际需求扩展：一次性工作可通过任务脚本完成，明确需要复用时再构建和验证工具或 Skill。完成依据是用户目标对应的实际结果与验收事实。

本项目处于开发阶段，以当前实现和最新决定为准；不维护旧接口和历史会话格式的兼容或迁移。开发约定见 [AGENTS.md](AGENTS.md)。

当前用法、专项说明与历史设计的入口见[文档导航](docs/README.md)，当前目录结构见[源码地图](file_map.md)。

## 能力边界

- 主会话由单个 Agent 决策，可提交并发后台作业、保存任务进度并恢复会话；不提供多 Agent 编排。Windows 是主要实际验收平台。
- 开发能力覆盖文件编辑、项目探测、测试、构建与静态检查。命令、外挂和语言服务依赖本机已安装的程序；应用层授权与进程隔离不构成操作系统安全沙箱。
- 网络能力包括公开搜索、正文读取和可选 Chromium 动态页面读取。`render_web_page` 使用独立浏览器，只执行 GET，不复用用户登录状态。
- [浏览器扩展](src/genesisai/app/assets/browser_extension/README.md)通过 Native Messaging 接入用户明确授权的标签页，可观察页面、截图和操作元素；真实扩展与 UI 修复验收仍在进行，当前不宣称该链路已通过验收。
- [运行服务](docs/运行服务与多入口.md)让 CLI 和网页共享会话、审批与事件；[定时任务](docs/定时任务.md)在宿主运行期间触发，支持一次、间隔和每日计划。
- 静态图片可交给已确认支持视觉输入的模型；本地音视频通过可选工具抽帧、提取音轨和转写，不直接作为音视频消息发送给模型。
- Office 支持内容提取、基础创建与有限编辑；不重算 Excel 公式，不承诺复杂原稿的高保真编辑或视觉排版验收。扫描 PDF 可使用可选本地 OCR。

## 使用与商业授权

GenesisAI 采用 **Apache License 2.0 附 Commons Clause 1.0**，以源码可用方式发布。个人和企业可以用它开发自己的产品，包括收费产品。如果你向第三方收取费用或其他对价，而所提供的产品或服务的价值全部或主要来自 GenesisAI 的功能，请先向授权方 `kyt-user` 取得单独商业授权。完整条款见 [LICENSE](LICENSE)，常见场景见[商业使用说明](docs/商业使用说明.md)。

## 安装

需要 Python 3.11 或更高版本。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev,office]"
```

基础安装不包含办公库：

```powershell
.venv\Scripts\python.exe -m pip install -e .
```

### Linux / WSL / SSH（无桌面）

使用普通用户账号，在 Linux 的仓库副本根目录安装。先确认 `python3 --version` 为 **3.11 或更高**；若系统自带版本较旧，下面的 `python3` 换成已安装的新版解释器，例如 `python3.12`，无需替换系统 Python。

WSL 建议将 Linux 副本和虚拟环境放在 Linux 文件系统中，例如 `~/projects/GenesisAI`。Windows 与 Linux 的虚拟环境不能复用；若两边共用同一个源码目录，将 Linux 环境建在源码目录之外，例如 `$HOME/.venvs/genesisai-linux`，并将本节命令中的 `.venv` 相应替换为该绝对路径，保留 Windows 原有的 `.venv`。这样也避免把 Linux 环境内的依赖识别成项目源码。

```bash
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/genesis --help
```

基础 CLI 不需要桌面、Qt、`.[pet]` 或 `.[terminal]`；Linux PTY 使用标准库。办公处理需要时再安装 `.[office]`。桌宠和图片剪贴板需要相应图形会话；仅通过 SSH 连接服务器时，可用 `--image /绝对路径/图片.png` 附加服务器上已有的图片。

首次为服务器账号设置独立状态目录时，可在启动 shell 中使用下列配置；`umask 077` 约束后续新建文件的权限，不改变已有文件权限。以后每次启动均使用相同的 `GENESISAI_HOME`，才能读取同一份历史。

```bash
umask 077
export GENESISAI_HOME="$HOME/.genesisai-server"
mkdir -p "$GENESISAI_HOME"
.venv/bin/genesis --workspace /绝对路径/待维护项目
```

按下文“模型配置”准备密钥后，可以通过 SSH 交互操作，也可以执行一次任务后退出：

```bash
.venv/bin/genesis --workspace /绝对路径/待维护项目 --prompt "检查项目并报告需要维护的事项"
.venv/bin/genesis --session session_替换为实际会话编号
```

`--prompt` 在任务完成时返回退出码 `0`，未完成或需要确认时返回 `2` 并保留会话。用 `--session` 重新打开会话后，可处理审批或输入 `/resume` 继续；恢复会话使用原工作目录，无需再次传 `--workspace`。

### 桌宠（蓝色大肥鱼）

在仓库根目录安装桌宠依赖并启动 Genesis。

```powershell
.venv\Scripts\python.exe -m pip install -e ".[pet]"
.venv\Scripts\genesis.exe
```

Windows 与 Linux 使用同一套透明动画解码：`.[pet]` 会安装 Qt、农历库及带 FFmpeg 的 `imageio-ffmpeg`，无需另装 `gi`、PyGObject 或 GStreamer。Linux 安装命令为 `.venv/bin/python -m pip install -e ".[pet]"`，图形桌面仍需具备 Qt 所需的系统显示库；Wayland 会话默认通过 XWayland 显示桌宠，已设置的 `QT_QPA_PLATFORM` 会保留。

Windows 更新安装前请退出正在运行的 GenesisAI 和桌宠，避免 `genesis.exe`／`genesisai.exe` 被占用而出现 `WinError 5`。

在 Genesis 输入 `/pet` 打开蓝色大肥鱼，再次输入关闭。启动时她行屈膝礼并按时间问候；左键拖动、单击有专门回应，右键菜单可关闭，关闭时行礼道别。待机时呼吸、哼歌、小憩轮换，并不定时表演日常动作；执行任务时写代码，等待回答或确认时思考冒泡，完成后雀跃庆祝，失败时垂头叹气。会话状态与 agent 回复会显示在奶油色气泡里逐字吐出。批准或拒绝操作仍在终端输入。退出 CLI 时桌宠自动关闭。

### 粘贴图片

截图或复制图片后，在 Genesis 输入区按 **Alt+V**，输入行会显示 `[Image #1]`，多张图片依次编号。可继续输入说明，按 Enter 一起发送，也可以直接按 Enter 只发图片。提交后标记从输入区消失，并显示简短的“已提交”回执；运行中的新消息显示“已排队”。光标在文字起点时按 Backspace 移除最后一张图片，Ctrl+C 清空草稿，或用 `/attachments clear` 移除全部待发图片。无需先保存文件或输入路径。

终端能透传按键时也支持 Ctrl+V；Windows Terminal 等终端可能自行处理 Ctrl+V，此时用 Alt+V。普通文字粘贴保持原有行为。发送前请用 `/model` 选择支持图片的模型。

## 模型配置

等待审批时，输入 /approve 或“确认”只批准当前调用。等待时间不计入执行预算；单次确认没有固定等待过期时间，参数或资源变化后重新展示操作。自然追问缺少资料时会补查，无须另说“执行搜索”。

内部异常会显示诊断编号，可用 `/trace` 查看脱敏堆栈位置。部分结果显示“部分完成”，不会因已取得官网页面而自动标记完成。

默认模型配置随包安装。要自定义模型，可复制[默认配置](src/genesisai/model/default.yaml)，修改后通过 `genesis --config <文件路径>` 加载。例如：

```yaml
provider: deepseek
model: deepseek-v4-flash
generation:
  temperature: 0.6
  max_tokens: 8192
```

当前只维护 OpenAI 兼容模型协议，内置提供商为 DeepSeek、Qwen 按量 API 和 Qwen Token Plan。提供商默认端点、密钥变量名和协议差异由 `src/genesisai/model/` 管理；端点可按提供商配置覆盖，请求超时可通过模型配置或 CLI 调整。DeepSeek 密钥写入工作区根目录或 GenesisAI 根目录的 `.env`：

```dotenv
DEEPSEEK_API_KEY=replace_me
```

程序不会显示密钥，也不会读取 xiaoerAI 的环境文件。

模型 API Key 的优先级为 **进程环境变量 > 工作区 `.env` > GenesisAI 根目录 `.env` > 终端保存的 Key**（空值和纯空格视为未配置）。`--env-file` 指定文件时替代两个自动查找的 `.env`。按当前选定的提供商读取 `DEEPSEEK_API_KEY`、`DASHSCOPE_API_KEY` 或 `QWEN_TOKEN_PLAN`。

阿里云 Token Plan 用户在 `.env` 中填写 `QWEN_TOKEN_PLAN=套餐专属密钥`，然后运行 `genesis --auth` 或在会话中输入 `/auth`，选择「阿里云 Token Plan」及模型。默认模型为 `qwen3.8-flash`，支持自定义模型 ID。套餐使用 `https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1` 和 `sk-sp-` 开头的专属密钥。模型 YAML 对应 `provider: qwen_token_plan`。套餐接入与可用模型以[官方文档](https://platform.qianwenai.com/docs/token-plan/personal/token-plan-personal-quickstart)为准。

模型菜单和图片输入能力自动匹配 [models.dev](https://models.dev/) 目录，用户只需选择提供商与模型，无需声明能力。菜单可输入名称搜索；自定义输入优先匹配实际模型 ID，输入展示名时确认对应 ID 后保存。匹配同时核对当前接口地址，区分地区、按量与套餐服务。目录未收录的模型仍可配置，图片能力显示“未确认”，文字请求不因此被阻止；明确不支持文字输入、文字输出或工具调用的专用模型不进入任务模型菜单。

随安装包提供一份目录快照；查询时资料超过 24 小时或模型未命中，会尝试更新并缓存到 `~/.genesisai/cache/model-catalog.json`（随 `GENESISAI_HOME` 变化）。联网失败继续使用本地资料，更新尝试间隔至少 5 分钟。设置 `GENESISAI_MODEL_CATALOG_OFFLINE=1` 可只使用本地目录。目录更新不会改变已配置的模型 ID、接口、密钥或上下文预算。

环境和终端配置都没有可用 Key 时，交互模式首次提交任务时才提示输入；有环境 Key 时首次启动也不要求终端配置。`--auth` 或 `/auth` 仍可选择提供商和模型，但有对应环境 Key 时跳过密钥输入，且不将环境 Key 复制到 `~/.genesisai/config.json`。原有终端 Key 保留作回退。修改 `.env` 后重启程序生效；配置界面会显示实际使用的密钥来源。

## 启动

### 使用项目虚拟环境

完成安装后，在 GenesisAI 仓库根目录激活虚拟环境：

```powershell
.\.venv\Scripts\Activate.ps1
```

在已激活对应环境且位于仓库根目录的前提下，以下三种入口调用同一套 CLI 主逻辑：

```powershell
python cli.py
python -m genesisai
genesis
```

`python cli.py` 需要当前目录中存在 `cli.py`；`python -m genesisai` 需要当前 Python 环境已安装 GenesisAI；`genesis` 需要对应的命令入口位于 PATH 中。如果 PowerShell 提示无法识别 `genesis`，可在仓库根目录直接使用虚拟环境中的入口，无需激活：

```powershell
.\.venv\Scripts\genesis.exe
```

### Windows 全局启动

已完成上述安装后，可以把虚拟环境的 `Scripts` 目录加入当前用户的 PATH，以便在任意目录直接运行 `genesis`。在 GenesisAI 仓库根目录执行一次以下 PowerShell 命令，无需管理员权限：

```powershell
$genesisScripts = (Resolve-Path -LiteralPath '.\.venv\Scripts').Path
if (-not (Test-Path -LiteralPath (Join-Path $genesisScripts 'genesis.exe'))) {
    throw '未找到 genesis.exe，请先完成虚拟环境中的项目安装。'
}

$userPaths = @(
    [Environment]::GetEnvironmentVariable('Path', 'User') -split ';' |
        Where-Object { $_ }
)

if ($userPaths -notcontains $genesisScripts) {
    [Environment]::SetEnvironmentVariable(
        'Path',
        (($userPaths + $genesisScripts) -join ';'),
        'User'
    )
}

# 让当前 PowerShell 立即生效
if (($env:Path -split ';') -notcontains $genesisScripts) {
    $env:Path += ";$genesisScripts"
}
```

验证入口，并在需要处理的项目目录中启动：

```powershell
genesis --help
cd E:\my-project
genesis --workspace .
```

配置后无需激活虚拟环境，`genesis` 会使用其安装环境中的 Python；裸写 `python` 仍按 PATH 查找，不保证指向同一环境。此方式依赖现有仓库和 `.venv`，移动仓库或删除虚拟环境后需要更新 PATH 或重建安装。新终端若未识别命令，请完全退出并重新打开 Windows Terminal 或 VS Code。

全局可调用不改变默认工作区：单独运行 `genesis` 仍使用下述默认目录；处理当前目录请使用 `genesis --workspace .`。

### 会话与工作区

在交互终端运行 `genesis` 时，会先清屏再进入本地首页；`--help`、单次执行和输出重定向不会清屏。直接输入第一条任务开始新会话，空输入框按 ↑ 选择当前工作区最近的五段对话，或用 `/sessions` 浏览所有工作区的历史。打开后按原顺序显示最近三轮，`/history` 显示当前对话全文。仅浏览历史无需模型密钥，也不会创建空会话。

默认工作区是 `~/.genesisai/workspace`（Windows 为 `%USERPROFILE%\.genesisai\workspace`），首次启动自动创建。设置 `GENESISAI_HOME` 后，默认工作区随应用目录变为 `GENESISAI_HOME/workspace`。交互式和 `--prompt` 模式共用这个默认值，也可以用 `--workspace "E:\my-project"` 指定其他任务目录。提交任务时，所选模型会收到本次请求的会话上下文和相关工具结果，任务记录和工程索引由应用维护。

选择结果会作为可信运行时状态直接提供给 Agent。启动时指定的输入、输出目录必须位于当前任务工作区内；未指定输出目录时，相对输出写入工作区根目录。运行中的文件访问还受下述权限模式约束，`auto` 模式允许宿主绝对路径。所有项目的历史和附件统一保存于 `~/.genesisai/`（可用 `GENESISAI_HOME` 覆盖）。会话事件与执行状态写入 `state/genesis.sqlite3`，图片写入 `assets/images/`，项目扩展配置位于 `projects/<project_id>/`。会话保存原工作目录，使用 `/status` 查看任务与历史路径。指定其他工作区不会改变历史存储位置。

`--session` 只从统一历史目录读取当前格式的会话，不转换历史格式。清理已有用户数据前必须确认范围。模型终端配置保存于 `~/.genesisai/config.json`（可通过 `--config-dir` 指定）。

新会话默认使用用户审批。读取本地授权文件直接执行。写入、网络请求、运行命令、启动或调用 MCP 服务在有效范围授权内执行，其他调用单独审批。

```text
/permissions
/permissions user
/permissions auto
/authorizations
```

自动审批允许已启用的工具直接执行，内置文件工具可用绝对路径读写工作区外的宿主文件，命令以当前系统账号运行。可用 `--permissions user` 或 `--permissions auto` 指定启动模式。恢复会话时使用该会话保存的模式，`/new` 回到用户审批。

删除操作及外挂能力注册始终需要明确确认；外挂验收绑定当前测试版本。用 `/authorize JSON` 创建会话或当前任务的授权，`/revoke auth_...` 撤销；单次确认不按固定时间过期，但参数或资源变化必须重新确认。命令和外挂环境默认隔离，用 `env_from` 显式映射宿主变量。语法及边界见[范围授权与环境隔离](docs/范围授权与环境隔离.md)。

## 连续会话

完整输入输出日志统一写入 `~/.genesisai/logs/<session_id>.jsonl`，可用 `/logs` 查看路径。记录完整模型请求与响应、工具参数与结果、确认、重试及错误；认证信息脱敏。不再生成重复的截断摘要 `.log`。详见 [日志与可用性检查](docs/日志与可用性检查.md)。

`/new` 回到当前工作区首页，`/workspace 路径` 切换工作区；在首页发送任务才建立新会话。进入某个会话后，普通输入均追加到该会话。上一轮用户问题、回答、已读取来源和已加载 Skills 会保留。长会话会压缩早期内容，但保留最近一轮、目标、来源、变更和待办。重启后用 `--session SESSION_ID` 恢复，自动使用会话原工作目录；如同时提供 `--workspace`，必须与原目录一致。原目录已不存在时报告错误，不自动重新创建。

任务运行时，**Enter 把新消息排队**；要补充或纠正当前任务，使用 **Ctrl+Enter**、**Ctrl+S** 或 `/steer 补充内容`。空输入且没有待发图片时，会把最新一项排队消息转入当前任务；接收成功后才从队列移除。终端需能传递独立的 Ctrl+Enter 按键序列，无法识别时可用 Ctrl+S 或 `/steer`。Alt+Enter 仍用于换行。补充沿用当前任务与预算，在模型和工具的安全边界生效；界面区分已收到、已加入当前任务和下一轮模型请求开始，接收回执不表示已经执行。详见[消息补充规则](docs/用户指南.md#运行中排队与补充当前任务)。

消息插入的实施及自动验证已完成：32 个测试文件、601 项通过；本轮未调用付费模型，实体终端快捷键仍待人工验收。完整验证范围与边界见[交互待办](todo/2026-12-04-interaction-and-cache.md#交互-01消息排队与当前任务插入)。 提交前独立审查及修复复验另见[审查记录](todo/2026-12-04-prepush-review.md)，不同批次计数不直接相加。

## 主要命令

| 命令                                                                | 用途                                              |
| ------------------------------------------------------------------- | ------------------------------------------------- |
| `/help`、`/status`、`/history`、`/model`                    | 查看使用方法和当前状态                            |
| `/`、`/sessions`、`/new`、`/resume`、`/cancel`、`/exit` | 选择历史会话、创建会话或管理当前运行              |
| `/answer 文字或编号`                                              | 回答当前任务的澄清问题                            |
| `/steer 补充内容`                                                 | 调整当前任务；空内容时转入最新排队消息             |
| `/tools`                                                          | 按内置／外挂查看工具及可用状态                    |
| `/capabilities`                                                   | 查看内置与外挂的 Tool、Skill、MCP，以及草稿和报告 |
| `/create_tool 需求`、`/create_skill 需求`、`/create_mcp 需求` | 让 Agent 构建、测试并提交用户验收                 |
| `/queue`、`/queue resume`、`/queue clear`                     | 查看、继续或清空本次交互的排队消息                |
| `/pet`                                                            | 显示或关闭蓝色大肥鱼桌宠，任务运行中也可使用      |
| `/skills list\|search\|show\|load\|unload`                            | 管理按需 Skill                                    |
| `/logs`                                                           | 查看当前会话完整 JSONL 日志路径                   |
| `/project`、`/project rebuild`                                  | 查看项目任务与知识，重建工程索引                  |
| `/permissions`、`/approve`、`/reject`                         | 查看或处理权限                                    |
| `/budget`、`/trace`、`/compact`                               | 查看预算、脱敏执行链和压缩上下文                  |
| `/diff`                                                           | 查看本次文件变更记录                              |
| `/details`                                                        | 展开或收起工具输出                                |
| `/workflow [名称]`                                                | 列出工作区工作流，或展开指定工作流并执行          |
| `/auth`                                                           | 配置提供商、密钥与模型                            |

交互终端支持输入 `/` 实时选择命令、Tab 补全、Enter 发送、Alt+Enter 换行。`/help` 打开命令选择器，`/sessions` 选择历史会话，操作确认使用方向键和回车。

## 记忆库与上下文

应用默认上下文容量配置为 **400K tokens**，实际容量应按所选模型调整。日常工作上下文默认以 **48K tokens** 为压缩触发目标，与容量的 `compaction_trigger_ratio=0.6` 阈值取较小值；必要的当前消息仍可能超过该目标，最终请求始终受模型容量约束。当前任务的工具历史超过 12K tokens 时，较早的大结果折叠为摘要和原文引用，保留最近四条及最新工具批次。可在模型 `context` 中调整 `working_context_tokens`、`tool_history_tokens`、`preserve_recent_tools`。原始对话和工具结果保留，通过 `memory_search` / `memory_read` 按需查阅；图片按引用重新加载，音视频需先经本地媒体工具处理。

新任务默认采用有限预算：问答为 8 次模型请求、16 次工具调用、100K 累计 tokens、300 秒；执行任务为 16 次请求、48 次工具调用、500K 累计 tokens、900 秒。模型重试和摘要也占请求额度；发出请求前预留输入估算与最大输出，未知用量保守计入。可用 `--max-rounds`、`--max-tools`、`--token-budget`、`--seconds` 显式调整，`/budget` 查看消耗。前台作业由宿主等待并收取结果，等待期间不调用模型；显式后台服务和交互作业保持各自控制方式。实施和验证见[执行效率报告](todo/2026-12-08-execution-efficiency.md)。

`/memory` 支持 list、search、read、write、delete、export、rebuild、diagnostic、backup。知识修正使用版本号，删除先预览并显式确认。`/budget` 显示窗口、输入用量与图片预算。详见[记忆系统与扩展接口](docs/记忆系统架构.md)。

## 架构约束

- 主会话使用单个 `Runner`；显式测试 Skill 时，顺序运行独立测试会话，不共享生产工具服务。
- 每轮按任务和已加载 Skill 选择工具定义，模型可通过 `discover_tools` 查找其他可用能力。
- 内置工具使用严格类型的 Python `@tool` 单一声明；Prompt 和 Skill 使用严格 YAML。外挂使用统一 JSON 能力包，能力库管理不可变修订和测试报告。
- 历史、任务、索引、附件、日志与备份由应用维护；外挂 Tool、Skill、MCP 位于应用目录的 `capabilities/`，Workflow 与 LSP 配置位于 `projects/<project_id>/`。
- 项目知识携带来源、状态与版本；源码变化使依赖结论失效，原始历史仍可按引用查阅。用户项目只读取可选的 `AGENTS.md`。
- `run_commands` 接受一次调用一个程序的参数数组，Git 读写均受任务约束与授权控制，没有独立的“Git 只读”执行限制。普通程序不经过 shell 插值；Windows `.bat/.cmd` 入口由运行时封装调用 `cmd.exe`，shell 内置命令须显式指定解释器。

## 项目开发循环

代码任务按“策划 → 计划 → 执行 → 验收 → 修正”循环运行。Python 项目会识别 `pyproject.toml`、源码布局、项目虚拟环境和测试框架；`run_commands` 可自动选择 pytest、unittest，或在没有测试时执行语法编译检查。代码变更后，Runner 保留待验收状态，由项目验证器或模型按风险选择测试、构建、静态检查；普通文档可使用内容和差异核对，不会自动强制运行项目全套测试。run_commands 的 verification=build/static 记录显式检查的真实退出状态，要求验证的验收项仍须绑定当前修改版本。

项目探测也覆盖常见 Node、Rust 项目和多包布局。自动入口不明确时使用 `inspect_project` 查看探测结果，再显式指定 `cwd` 和 `command`。LSP 需另行安装和配置语言服务，当前提供定义、引用、拉取诊断及能力查询，不提供重命名、代码动作或格式化。

从零创建 `.py`、`.java`、`.html` 等源码文件以及开发任务短回复延续的补全方案已纳入主线。

项目知识可通过 `/memory export 新文件.md` 导出供人工审阅。应用不会把内部状态写入用户仓库。

## 文件能力

代码与常用文本支持读取、搜索、创建、哈希保护补丁、移动和删除，并保持可识别的编码、BOM 与换行。DOCX/XLSX 支持读取、创建和有限修改；PPTX/PDF 支持读取和基础创建。办公能力需要 `.[office]`，公式不会在 GenesisAI 中重新计算，任意原稿的高保真编辑不在 V1 范围内。

Office 默认写新路径；显式覆盖需要 `overwrite=true`、目标当前 `expected_sha256` 和有效写入授权，成功覆盖保留前态备份。OCR 使用 `.[ocr]`；音视频工具依赖 FFmpeg，语音转写另需 `.[speech]` 和本地 Whisper 模型。安装方式、分页、产物校验与识别边界见[本地文档与媒体能力](docs/本地文档与媒体能力.md)。

## 阶段目标

“单 Agent 开发底座与能力构建”阶段于 2026-11-09 收尾，交付与保留边界见[阶段收尾声明](todo/2026-11-09-stage-closeout.md)。后续已实施的工具声明、共享预算、多入口、定时任务及浏览器底座，按[本轮事项清单](todo/2026-12-09-workspace-work-items.md)分别记录提交与验收边界；[下一阶段主要目标](todo/2026-11-09-next-stage-goals.md)继续追踪复杂任务质量和 UI 闭环。桌宠独立快照与 DeepSeek Harness 装配建议见 [fishpet](fishpet/README.md)。

## 验证

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m genesisai.app.evals.simulation --mode offline
.venv\Scripts\python.exe -m genesisai.app.evals.python_development
.venv\Scripts\python.exe -m genesisai.app.evals.simulation --mode deepseek
```

Python 开发仿真使用 `agent_tests_workspace/` 作为只读源工作区，数据清单位于 `tests/python_development_dataset/`，覆盖完整开发循环、中断恢复与源码漂移、失败验收门禁。通用仿真数据位于 `tests/product_acceptance_dataset/`。真实模式会调用已配置的模型，其中网络研究案例会访问公开网络。

源码创建、短回复延续、完成门禁和终端安全的离线仿真可运行：

```powershell
.\.venv\Scripts\python.exe -m genesisai.app.evals.source_development
```

该套件覆盖 HTML 创建与静态验收、Python 创建与测试、Java 验证受限状态以及二进制扩展名拒绝，不调用远程模型。

详细用法见[用户指南](docs/用户指南.md)，当前实现结构见[源码地图](file_map.md)和[记忆系统架构](docs/记忆系统架构.md)。[GenesisAI 升级路线](docs/GenesisAI升级路线.md)保留历史设计；[问题及解决清单](docs/问题及解决清单/目录.md)保留当时的复现与验证。已记录的整合验收及其限制见[2026-11-07 最终审计](todo/2026-11-07-final-audit.md)，不代表每次新检出的代码都已重新执行全量测试。
