# 工具可用性实测：说明、默认值、分页与反馈

日期：2026-12-08。状态：实测完成，改进待办未实施。范围仅为工具可用性；不修改输出 token 预算或自我升级机制。

2026-12-09 后续实施与复验见 [工具可用性整改](2026-12-09-tool-usability-followup.md)。下文保留当时发现与原始命令；当前复跑脚本要求显式提供 `--output 新证据.json`，避免覆盖历史证据。

## 方法与覆盖范围

通过真实 `ToolRuntime.execute` 调用工具，经参数校验、权限策略、工作进程/作业执行及结果包装，再通过 `ToolRuntime.model_content` 检查模型实际收到的内容。没有用假结果替代工具返回，也没有调用付费模型。

两轮共 **62 次调用、19 个工具**。首轮 50 次、对照补测 12 次；包含故意缺参数、文件不存在、命令非零退出等负向场景，这些预期失败不能计算成工具故障率。读取了当前环境可提供的 **49 个工具定义**，不代表实测了全部工具或全部分支。

实测工具：`read_files`、`list_files`、`search_codebase`、`editor`、`run_commands`、`read_job`、`stop_job`、`write_job_input`、`inspect_project`、`discover_tools`、`memory_read`、`memory_search`、`memory_write`、`plan`、`calculate_price`、`read_image`、`use_skill`、`docx_read`、`xlsx_read`。

所有文件、会话状态、命令和交互进程都使用本次生成的临时资源；没有修改业务源码、现有用户配置或真实会话，没有执行删除操作。只停止本次创建的测试进程。网络、真实模型图片输入、MCP/LSP、媒体和其余 Office 工具未验证。

复现脚本：[tool_usability_probe.py](tool_usability_probe.py)。原始证据：[首轮](2026-12-08-tool-usability-evidence.json)、[对照补测](2026-12-08-tool-usability-followup.json)，包含实际参数、完整结果、模型可见投影及当时工具定义。证据中的临时路径只用于定位该轮夹具。

```powershell
.\.venv\Scripts\python.exe todo/tool_usability_probe.py
.\.venv\Scripts\python.exe todo/tool_usability_probe.py --follow-up
```

脚本只调用工具，不模拟 LLM 的选择能力；本报告衡量接口是否容易正确使用、能否沿提示恢复，不声称测得真实模型成功率。

## 结论

`read_job` 不是孤例。跨工具出现未公开默认值、条件参数说明不足、错误诊断不够具体、分页元数据被通用截断隐藏等问题。还发现命令输出编码问题，说明并非仅完善提示词就能解决。

同时，列表分页、Office 的 `next` 参数包、字段级 Schema 错误、计划版本校验等已有良好基础，无需统一重写所有工具。

## 已复现的问题

### TU-01：read_job 的输出开关不明显，limit 可以无声失效

首轮“失败作业默认读取”传 `job_id` 和 `limit=100`，返回 `status=failed`、`exit_code=3`、`output_bytes=49`，却是 `text=''`、`next_offset=0`、`more=true`。增加 `output=true` 才取回正文。“作业仅limit”在正常作业中也有相同行为。

当前工具定义的 `output` 只有 boolean 类型，没有默认值或解释；`limit` 也没说明不打开 `output` 就不会读取。结果未提供可直接调用的下一步参数，容易反复查询同一空页。

建议：指定作业时默认提供有界输出，或显式区分状态与输出模式；任何被模式禁用的参数都应明确说明或校验。错误结果附带有界诊断，避免只看状态或绕读程序状态目录。

### TU-02：editor 默认新建位置不在工作区，定义中未说明

首轮调用 `editor(operation='create', path='created.txt', content='临时测试')` 成功，但文件实际写入独立 `output/created.txt`，工作区没有该文件。

对照补测加 `scope='workspace'` 后才写入 `workspace/created.txt`。定义中的 `scope` 只有字符串长度约束，没有合法值、默认值或适用操作说明；顶层说明也未解释相对路径的新建语义。

这是默认行为与可见契约脱节，并非文件写入失败。建议明确工作区与产物目录的用途、合法枚举和默认规则，并在预览中展示实际绝对目标路径。不要让模型凭经验假定相对路径总相对于 cwd。

### TU-03：缺文件和编辑冲突缺少足以恢复的信息

- `read_files(path='missing.txt')` 返回 `execution_error / 工具执行失败：FileNotFoundError`，不说明哪个授权路径不存在。
- 同时读取存在的 `notes.txt` 和不存在的 `missing.txt` 时，整批仍返回同一笼统错误，没有指出失败条目，也没有交付前一文件内容。是否允许部分成功可以单独决定，但至少应返回失败路径与执行范围。
- `editor` 中 old_text 零次匹配和两次匹配都返回“必须恰好出现一次”，无法区分应该重读文件还是扩大上下文。
- 不带行号的 `@@` 补丁返回“无法识别的 unified diff 内容”；合法的 `@@ -3,1 +3,1 @@` 对照调用成功。工具说明没有给出所接受的 unified diff 最小格式。

建议：使用结构化错误详情携带允许公开的路径、匹配次数、具体参数或解析位置和可执行修正提示；不必回显完整用户正文或内部堆栈。

### TU-04：工具自己的分页信息会被外层输出截断隐藏

`read_files(limit=30000, max_output_chars=30000)` 成功，完整结果 31,993 字符，包含 `remaining_requests`。但模型可见内容被通用投影压到 12,000 字符，只剩 `ok/truncated/ref/chars/preview`，续读参数不在预览中。

使用返回的 `output_...` 引用调用 `memory_read` 能读回完整结果，因此未观察到数据丢失；问题在于模型必须再分页读取一份序列化工具结果，才能找到本来可以直接使用的续读参数。可请求的工具结果预算与模型交付预算不一致。

建议：通用投影优先保留状态、错误、覆盖范围和续读参数，把正文放进存档；返回可直接执行的读取动作。允许大页时，也应告知会转为引用交付，避免一次生成大页再包一层分页。

### TU-05：成功语义有多层，说明没有统一解释

退出码 3 的命令在 `run_commands` 中返回外层 `ok=true`，内层是 `status=failed`、`passed=false`；`read_job` 查询这个失败作业也返回 `ok=true`。

“成功查询一个失败作业”在语义上可以成立，状态字段也确实存在，不能直接判为虚报执行成功。但相邻工具主要以 `ok=false` 表示失败，模型需要自行理解这个差异。

建议统一说明并突出两层事实：调用是否完成，以及业务动作实际状态。终端或测试成功不得只依据外层 `ok`；失败输出和验证结论应一眼可见，不埋在大量宿主元数据中。

### TU-06：Windows 默认编码与命令输出解码不一致

对照补测执行同一 Python 的两种调用：

```text
python -c "import sys;print(sys.stdout.encoding);print('中文输出')"
工具返回：gbk + 乱码

python -X utf8 -c "import sys;print(sys.stdout.encoding);print('中文输出')"
工具返回：utf-8 + 中文输出
```

`run_commands` 和随后 `read_job` 都受影响。`StreamOutput` 固定以 UTF-8 且 `errors='replace'` 解码，GBK 字节被替换后再保存，后续读取无法恢复原中文。此次结果来自真实工具返回，而非终端显示编码猜测。

建议明确命令输出编码契约：对可控 Python 进程统一 UTF-8，其他程序允许明确指定/识别其输出编码并给出异常诊断；不要静默用替换字符吞掉错误正文。不得假定强制一个环境变量能修复所有外部程序。

### TU-07：交互输入失败后的提示可能指向不存在的回执

本环境中，创建 pipe 交互作业并确认 `control_ready=true` 后，`write_job_input` 仍返回 `job_control_unavailable`，表示尚未发送提交帧，并提示查询 `input_...`。照此提示调用 `read_job(job_id,input_id)`，得到 `unknown_input`。

这条恢复建议无法完成闭环。连接失败是否由当前受限运行环境引起尚未确定，不据此宣称普通桌面环境中的管道功能普遍不可用。已确认的是：未创建回执时不应要求模型查询一个不存在的回执。错误应区分“未持久化/明确未发送”“已接受待发送”“结果未知”，并返回对应的有效后续动作。

## 表现良好的对照

| 工具/路径 | 实测结果 |
| --- | --- |
| `read_files` 小页 | `remaining_requests` 可原样作为 `files` 继续读取 |
| `list_files` | 首屏提供 `next_offset`，后续调用能继续分页 |
| `docx_read` | 长段落按 `text_offset` 切分，`next` 包含路径、偏移和哈希，原样续读成功 |
| `xlsx_read` | 默认返回工作表目录，与说明一致；指定工作表后返回单元格并提供 `next`；未知表名明确报错 |
| `run_commands` 参数类型 | 把 command 传成字符串时，错误精确定位 `$.command`，给出期望 array 与实际 string |
| `search_codebase` | 非法正则返回具体解析位置；正常结果包含附近文本及 `read_request` |
| `plan` | 读取返回 `plan_revision`，缺少更新版本时明确指出 `expected_revision` |
| `memory_search/read/write` | 无条件搜索、未知引用、无来源写入分别返回清楚的条件/引用/来源错误；已存档输出引用可读回 |
| `calculate_price` | 按 user 给定单价与数量正常生成派生计算结果与来源 |
| `read_image` | 未配置图片能力时明确提示选择图片模型，没有伪装为图片已读取 |
| `use_skill` | 缺 stage 时 Schema 准确指出字段；补齐后未知技能明确返回 unknown_skill |
| `stop_job` | 本次自建作业可停止，返回实际 stopped 状态 |

## 工具定义层的共性观察

在 49 个当前可用定义中，抽查顶层 `offset/limit/output/scope/mode/operation/background/text_offset` 共 58 个字段，其中 55 个字段没有字段级 description。部分语义已在工具总说明中解释，因此这个数量不是缺陷率，也不意味着每个字段都需要冗长说明。

需要优先补的是存在多种合理解释的字段：默认位置、条件开关、页单位、互斥参数、有效值和操作所需字段。`limit` 在不同工具中分别指字符、字节、文件/命中数量、段落或单元格；可以保留各领域单位，但必须在定义和结果中明示。

## 改进待办与验收顺序

- [ ] 先处理 TU-01、TU-06：确保作业失败信息能取得且中文不损坏。
- [ ] 处理 TU-02、TU-03：公开实际写入位置，完善缺文件、匹配冲突、补丁语法的错误详情与示例。
- [ ] 在通用结果投影层解决 TU-04，优先保留分页和失败控制信息。
- [ ] 统一 TU-05 的执行状态契约，明确外层调用成功与内层业务失败；复用已有执行状态判断，不另造相互冲突的成功标志。
- [ ] 在可控的连接失败与正常管道环境中复测 TU-07，确保每条恢复提示都指向真实可用动作。
- [ ] 同步更新工具定义、提示词、调用方和测试，替换接口时清理旧参数，不增加仅为兼容而存在的分支。
- [ ] 用同一组输入重新实测：仅依赖工具定义和上次返回，应能完成分页、恢复和正确判定结果；不要求模型去读实现源码猜参数。

本次新增内容仅为审计脚本、证据和待办。业务工具尚未修改；未把有意构造的错误调用或特定环境限制夸大为整体不可用。
