# 复杂任务失败分析与发送范围更正

日期：2026-12-09。只读分析原比较记录；仅修正未来验收驱动的文件权限接缝，未修改生产策略、冻结源码、原 manifest、原 outbound-scope、会话或验收器，未新增真实模型请求。逐请求统计见[审计 JSON](evidence/2026-12-09-complex-budget-failure-analysis.json)。

## 原始响应说明了什么

有效基线 baseline-3 的第 3、4、5 次调用均为 `finish_reason=length`，每次 `completion_tokens=reasoning_tokens=4096`，`content` 长度为 0，工具调用数为 0。它在生成回答或操作之前耗尽推理额度。没有证据说这三次是代码正文过长，也没有不完整工具参数被执行。

有效候选 candidate-4 第 3 次同样 `length`，但其中 3713 Token 是 reasoning，剩余部分开始生成 `editor` 参数；参数 JSON 仅 1075 字符且不完整，运行时正确拒绝执行。第 4 次完整响应随后发出解释器信息检查；第 5 次误用 `create` 新建已经存在的 `parser.py`，得到 `target_exists / not_started`；第 7、8 次分别使用 `replace` 修改 parser/stats 成功。

候选最终停止是下一请求预算预留不足，已知 256873、剩余 43127、所需 49442；不是网络故障或工具执行中断。两组质量结论继续是 0/11 与 7/11，均未完成。单个整包快照对比不能把差异归因于共享预算模块。

原始日志位置（相对 `temp/complex-budget-ab-20261209-a/`）：

- 基线：`baseline/attempt-3/state/logs/session_27e994dde6ad4bee.jsonl`，重点 `model_c4c222db3bed46f1`、`model_a3aabd970bb74d99`、`model_102677df3560486d`。
- 候选：`candidate/attempt-4/state/logs/session_2e1a29064dc54605.jsonl`，截断调用 `model_5f3944883998460a`；完整轮次统计与日志哈希已入审计 JSON，不复制推理正文。

## 4096 是哪一层的设置

`tests/manual/live_complex_budget_compare.py` 的 manifest 明确固定 `generation.max_tokens=4096`、`context.strategy=basic`，这是本次实验配置，不能据此说所有产品默认都为 4096。

生产入口有两条具体路径：

1. `src/genesisai/model/default.yaml:5` 的 YAML 默认为 8192。`ContextBudgeter.configure`（`core/prompt/context_budgeter.py:56`）会把输出预留提升至显式 generation 上限，`agent/recovery.py:56` 再据有效配置发送。因此该路径不会被 YAML 中的 4096 reserve 静默压回 4096。
2. 持久 ProviderSettings 路径（`model/config.py:_build_from_settings`）不合并上述 YAML generation。当前只读检查得到 provider=deepseek、model=deepseek-flash、generation={}，context 没有输出预留值；于是采用 `shared/context_config.py:9` 的 4096。该实际设置也不是此次固定的 v4 flash 模型配置。

DeepSeek 适配器 `model/providers/deepseek.py:11` 默认开启 thinking、effort=low。此次真实 usage 证明推理占用了输出额度；不用外推未查证的供应商容量或计费规则。`basic` 与产品默认 `agentic` 也要分开：两个有效运行的最终 context 都 `folded=false`；基线估计 23412 小于触发 38507，候选最后一次未发送请求的准备估计 38666 小于触发 40929。因此这次不能把失败简单归因于 basic 禁用了摘要。

## 可明确定位的产品修正

**第一优先：补齐明确的禁网否定识别。** 冻结版本 `core/prompt/task_protocols.py:16` 的 `_NETWORK_DENIAL` 遗漏“不能联网”。固定任务原文正是“不能联网、安装依赖或修改工作区之外的文件”；该版本又在约 276 行因“联网”一词加入 web 路由。两个有效会话持久状态均为 `network_forbidden=false`、能力路由含 web，首请求实际下发 `fetch_web_content`、`fetch_private_resource`、`calculate_price`。没有实际网络工具调用，但约束识别与工具选择已经错了。最小改动是扩展明确否定及解除规则，并以整句验证：禁网为真、允许工作区修改，网络工具不下发且正式执行入口仍拒绝。此修复已由主线程另分配，不在本分析里改生产代码。

**第二优先：去除未引用的 Schema 定义，保留严格校验。** 两组首请求工具数同为 15，但序列化工具 JSON 从基线 17389 字符增为候选 38928；其中 editor 从 2629 增为 10471。此处是字符测量，不是供应商 Token 估计。`core/tools/declaration.py:50` 的 `_complete_schema` 无条件给所有参数 Schema 附加递归 JsonValue 定义，即使完全没有对应 `$ref`。对冻结候选首请求仅删除没有引用的 `$defs`，字符数从 38928 变为 35433，语义无需放宽。建议先做这个局部编译修正，测试无 JsonValue 不附加定义、有嵌套 JsonValue 保留定义、所有原有拒绝行为不变；不要一并重写联合/默认值语义。editor 在约 450–464 行同时保留合并 properties 与各操作分支，也存在重复描述，但更深的压缩应单独验证 provider 接受性，不作为本轮最小修改。

**第三优先：区分推理耗尽与正文/参数截断。** `agent/loop.py:764` 仅把 content/calls 传给 `_handle_length`；`agent/recovery.py:385` 因没有 calls 而统一反馈“回答被截断”。最小修正是传入完整 Response 或明确的 usage/内容类别：reasoning-only、参数截断、正文截断分别给出真实诊断，记录本次生效输出上限。保持同一共享预算和既有有界恢复，不执行不完整调用、不自动提高用户显式上限，也不偷偷关闭 thinking。可用 FakeModel 验证三类输出和无重复执行，不需要付费调参。是否统一默认上限、给推理/操作阶段配置不同额度，须以后单独校准；这次不能直接据一次实验把全局上限翻倍。

## 不宜据此做的改动

editor 本身没有出现“合法替换被误拒绝”：`kernel/editor/implementation.py:82` 对已有目标拒绝 create 是正确行为，实际反馈已明确“请使用补丁修改”，后续 replace 成功。可以在 `kernel/editor/tool.py` 的说明中再强调“create 仅用于不存在的路径，已有文件先读再 replace/patch，无需删除重建”，但优先级低于上述三项。不能为了消除一次模型误用而把 create 改成隐式覆盖或自动删除。

上下文确有可见重复：候选额外读取 `task.txt`，其任务内容已在用户消息中；项目引用和项目检索目录每轮继续携带；候选第 8 次消息中累计 assistant reasoning 为 12192 字符。它们不等同全部可安全删除：`openai_compatible.py:355` 与 DeepSeek 适配器有明确 reasoning wire 字段处理，改历史必须先核对适配器合同。`read_job` 虽同时含 text/result 字段，本次各项 text 实际为空，不能误报成同一文件正文重复两份。原始结果应继续完整留存；若以后做模型可见投影，可先去除已完成作业的重复调度元数据，并保留状态、退出码、来源及续读定位，单独测试，不更改原始账本。

工具选择软额度目前来自 `ToolRuntime.definitions` 的 `input_limit // 8`（约 320 行），而非本任务剩余 Token。它是可研究的改进点，但本次最小方案应先修错误 web 路由与无用 Schema，避免一次性引入新的动态选择政策。本报告不给这些建议赋予预计节省率。

## 数据范围审计更正与未来驱动修复

此前 `outbound-scope.json` 的“Access 只授予 workspace+acceptance”来自只检查构造参数，遗漏 `ToolRuntime.set_permission`（约 559 行）在 auto 模式把 `host_access=True`。这不是强制路径边界。原复核材料、自动拒绝及之后同命令获批的记录原样保留；本次更正没有为旧运行补造权限限制或追改原证据。

审计了全部 23 条已记录 `provider_request`、对应 model_input 与工具回执：

- 可解码文件正文范围：合成夹具、固定 acceptance.py、候选第四次读取的 task.txt 副本；无其他文件正文。项目引用标题也仅六个夹具文件。
- 候选第四次曾成功列举父 attempt 目录，传入文件名和大小，包括 report.json；没有读取该报告正文。解释器版本/路径、当前作业元数据和临时绝对路径也进入上下文。
- 应用正常系统提示与工具说明/Schema 是请求内容，不能混同“完全没有应用内容”。未观察到 GenesisAI 业务 Python 实现、用户原始文件/历史日志、凭据正文进入这些脱敏 JSON 请求；认证密钥按适配器仅用于正常 API 认证。日志审计不是完整网络抓包，未见泄漏不是权限保证。

未来驱动现在初始化 Runtime 后显式设置 `host_access=False`，roots 精确为 workspace 与固定 acceptance.py，output/workspace 为合成工作区；不再依赖初始 Access 参数。离线预检 `temp/complex-budget-confirmation-preflight-20261209-d/report.json` 中三项真实文件工具检查通过：拒绝父 attempt 目录、拒绝冻结目录的无关 GenesisAI 源码、允许固定验收器。之后实际 start→暂停→同 Session 恢复→三项批准→真实 worker 删除→真实命令验收→completed 仍通过，Run/scope 不变，模拟请求 3、Token 300，smoke 未变。

这只收紧文件工具；`run_commands` 仍不是 OS 沙箱，任务命令需要独立审计。旧快照、旧会话与全部用量不变，没有重新执行原 A/B。原结果仍是“有效比较均未完整验收”，未来驱动修正也不能追溯改善这项结论。
