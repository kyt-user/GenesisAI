# 固定复杂开发任务的真实模型比较

日期：2026-12-09。状态：有效基线与候选均已运行至正式停止条件，**两组均未完成完整验收**。候选完成了部分实现，预算准入正常阻止下一次请求；本次证据不能支持“已降低复杂任务成本”或“复杂任务验收通过”的结论。

## 固定负载与环境

任务是标准库 `eventlog` JSONL 分析器：跨多个模块实现严格字段检查、带时区时间归一化、跨文件去重、物理行号诊断、过滤与统计、JSON/CSV CLI、退出码、README 和测试。初始目录只有 6 个合成文件，三个核心函数抛出 `NotImplementedError`。任务正文与验收器由人工固定，执行模型可读取验收器，禁止改写验收器和已有 smoke 测试。

- 基线：`02d5afdbb496ddb414ddf59e112caa2933205f1d`，有效结果使用 baseline attempt-3。
- 候选：从基础提交 `5438e4980d9c3270e02cb7e01b47278568606f73` 加当时未提交代码复制出的冻结快照，包含后来提交为 `4c8da1c` 的共享预算实现。有效结果使用 candidate attempt-4。**版本以快照逐文件哈希为准，不指代后续变化的当前 HEAD。**
- 两组有效运行均为 DeepSeek `deepseek-v4-flash`，目标 API 主机 `api.deepseek.com`；没有修改用户模型配置。输出上限 4096，输入上下文上限 100000、策略 `basic`。
- 两组均为 300000 Token、24 次请求、60 次工具尝试、900 秒。相同网络超时与重试配置。输入任务只有各自工作区/解释器的绝对路径不同。
- 每组独立 venv 通过 `.pth` 绑定冻结源码，共用同一已安装第三方依赖目录。主进程和真实 `-I` 工作进程的模块路径与 SHA-256 在付费前核验；另有真实 read_files/run_commands 离线管线预检。
- 外部不可变验收器含 11 个测试方法及额外 subtest。两组结束后，验收器、smoke 和运行源码哈希均未变化。

候选冻结的是当时整份 `agent/core/model/shared` 及包入口，包含本轮多项修改，并非只替换共享预算模块。它也不代表随后增加浏览器工具后的最新工具目录。候选通过 7 项测试不能归因于共享预算这一单项；本次只能评价这两个固定整包快照在该负载上的实际结果。

原始记录根目录：`temp/complex-budget-ab-20261209-a/`。`manifest.json`、`attempt-3-manifest.json`、`attempt-4-manifest.json` 保存源码逐文件清单、输入哈希与配置。可版本控制的去重摘要见 [证据 JSON](evidence/2026-12-09-complex-budget-comparison.json)。基线源码清单摘要为 `1ebb5c1279bbc5c020f88588935b91a443133fbf5bc5477168e97a375e113dd3`，候选为 `31f778f7b7ed3c74141e6701cf7bfecc526734604ccd9a21f2983ef404e6f60f`。

## 有效比较结果

| 结果 | 基线 attempt-3 | 候选 attempt-4 |
| --- | --- | --- |
| 正式停止状态 | `partial / recovery_stalled` | `limit_reached / request_budget` |
| 模型请求数 | 5 | 8 |
| 已知实际 Token | 119953 | 256873 |
| 输入 / 输出 Token | 107365 / 12588 | 246648 / 10225 |
| 记录的执行耗时 | 73.77 秒 | 83.87 秒 |
| 固定测试方法通过 | 0 / 11 | 7 / 11 |
| 完整验收 | 未通过 | 未通过 |

基线读取资料后连续三次 `finish_reason=length`，每次 4096 个 completion Token 全部计为 reasoning Token，正文为空、工具调用为空；实际是推理阶段耗尽输出额度，尚未生成回答或代码调用。正式恢复策略使用“回答被截断”的通用提示，最后以无新进展停止，没有写入实现。此结果属于有效模型执行失败，没有重跑基线。此前笼统称为“截断回答”，本次按原始 usage 明确更正。

候选在一次 `editor create` 因目标已存在失败后继续读取，并成功修改 `parser.py` 和 `stats.py`。这两部分通过相应验收，但 `cli.py` 仍为占位实现、README 尚不存在：最终 3 个 CLI 测试失败、文档布局测试报错，其余 7 项通过。候选第四次运行没有请求删除确认；预先限定的确认策略未实际使用。

候选已结算 256873 Token，剩余额度 43127；下一次请求估计需预留 49442，因此在发送前被拒绝，账本保持 8 次实际请求、0 unknown、0 pending，随后封口。没有把“尚有部分额度”解释为可以透支下一次请求，也没有重开预算完成任务。

两组都未交付完整产物，不能用其 Token 差值计算成功任务的节省率。候选部分实现比基线多，但消耗也更多；这是一次固定负载观察，不能证明默认策略在广泛复杂任务上已经校准。本次驱动明确设置 4096 输出上限和 basic 策略，不能直接等同所有产品默认入口；具体默认来源与候选第 3 次不完整工具参数见[失败分析](2026-12-09-complex-budget-failure-analysis.md)。没有通过追加付费调参挑选更好的结果，也不与此前不同负载、不同模型或约 9M Token 的历史会话计算百分比。

## 全部真实尝试与成本口径

| 尝试 | 模型 | 请求 | 已知实际 Token | 结果及处理 |
| --- | --- | ---: | ---: | --- |
| baseline-1 | Qwen `qwen3.8-flash` | 1 | 未知 | 403 `AccessDenied.Unpurchased`；保留 14500 Token 预留，不视为零费用；不进入性能比较 |
| baseline-2 | DeepSeek v4 flash | 3 | 50192 | 驱动仅隔离主进程，真实 `-I` worker 仍加载全局候选包，产生混版接口错误；保留原记录，修复独立 venv 后新增尝试 |
| baseline-3 | DeepSeek v4 flash | 5 | 119953 | 有效模型截断失败，保留作为最终基线 |
| candidate-3 | DeepSeek v4 flash | 6 | 163040 | 停在删除合成占位文件的确认；恢复驱动错误导致原范围封口，不能作为完整候选结论 |
| candidate-4 | DeepSeek v4 flash | 8 | 256873 | 有效预算停止，部分实现，最终候选；不再重跑 |

累计 **23 次真实请求，590058 已知实际 Token，另有 1 次未知用量保守占用 14500 Token**，合计已知加预留为 **604558**。这是 Token 口径，不是货币账单；未知预留也不是供应商确认用量。candidate-3 的确认续跑报告保存同一会话累计快照，两次续跑均没有新增模型请求，不能重复计入总数。所有 FakeModel 预检为离线模拟，不计真实请求/用量。

candidate-3 的确认分两段保留在 `report-continuation-1.json` 与 `report-continuation-2.json`：第一次因 Windows CRLF 与固定字符串的字节比较差异，在动作前停止；更正为保留实际字节备份后，第二次因新 `RunControl` 没有绑定原任务的 inbox，在 `confirm` 入口失败。正式应用本来就恢复持久 inbox，这是手写驱动误用；三个合成文件均未删除。没有回滚或重开已封口账本。

首次 Qwen 尝试的驱动另遇输出编码故障，原始 Session/logs 保留，报告由持久状态重建。随后所有独立解释器与验收子进程显式使用 UTF-8；该基础设施问题不伪装为模型任务失败，也没有覆盖失败记录。

## 驱动的离线恢复验收

`tests/manual/complex_budget_driver_preflight.py` 在候选固定 venv 中完成真实链路：FakeModel 发出三个删除动作 → 等待确认 → 关闭 runtime → 从磁盘恢复同一个 Session → `load_steering_inbox` 绑定原 Run → 逐项备份并批准 → 真实 worker 删除 → 真实 run_commands 检查文件不存在 → `completed`。

通过证据是 `temp/complex-budget-confirmation-preflight-20261209-c/report.json`：Run 和范围不变，请求从 1 到 3、模拟实际 Token 从 100 到 300、工具计数 4，终态封口；三份原文和哈希已备份，smoke 未变。前两个离线演练记录亦保留；它们因 FakeModel 未提供静态验收步骤而未完成，未发生外部模型费用。后续使用正式持久 inbox 接线，没有修改产品 Runner 来迁就驱动。

人工确认范围仅为本次生成的 `workspace/eventlog/{parser,stats,cli}.py` 原始占位文件，必须与固定夹具及基线原文一致，先备份实际字节及哈希，再确认当前单项删除。没有授权其他路径、用户原始文件或不可变验收文件。最终有效候选没有进入该确认路径。

候选第四次第一次启动前，自动审批因“可能发送私有源码至未明确授权的 DeepSeek”拒绝，未发生请求。随后提交 `outbound-scope.json` 与 `api.deepseek.com` 主机说明，同一命令复核获准，没有换执行路径绕过拒绝。

**权限审计更正：上述复核材料的“Access 只授予合成 workspace 和 acceptance”是过强断言。** 当时只检查了 Access 构造参数，遗漏 `ToolRuntime.set_permission('auto')` 会将 `host_access` 设为 True。旧运行并没有强制文件工具保持在这些路径内，任务提示里的限制不能替代权限保证。原 `outbound-scope.json`、审批过程、快照及会话均保留，不覆盖或追改成新限制。

本次另审计全部 23 条已记录 `provider_request` 及对应上下文/工具回执：文件正文仅见合成工作区、固定验收器与任务副本；项目引用标题仅六个夹具路径。候选第四次确实列举了父 attempt 目录，看到 `report.json` 等文件名/大小，并读取 `task.txt` 正文；没有观察到 GenesisAI 业务实现源码、用户历史文件或凭据正文进入这些脱敏请求日志。正常系统提示/工具 Schema、临时绝对路径和当前作业/解释器元数据也是发送内容。这个事实结论不是宿主权限保证，也不是完整线缆抓包证明；详见[数据范围审计](evidence/2026-12-09-complex-budget-failure-analysis.json)。

未来驱动已在 Runtime 初始化后显式 `host_access=False`，文件读取只保留工作区及固定 `acceptance.py`，文件写入限工作区。独立解释器离线预检 `temp/complex-budget-confirmation-preflight-20261209-d/report.json` 证明真实文件工具拒绝父 attempt 目录和无关源码、允许固定验收器，随后同 Run 确认恢复与真实工具验收仍完成。任意命令仍不是 OS 沙箱，不能宣称操作系统级隔离。该修正没有用于重跑旧比较，旧结果和用量不变。

## 可复核入口

- 固定夹具：`tests/manual/complex_budget_fixture.py`。
- 快照准备、真实执行、原会话确认续跑与不可变验收：`tests/manual/live_complex_budget_compare.py`。
- 无网络模型的完整确认恢复预检：`tests/manual/complex_budget_driver_preflight.py`。
- 原始结果：`baseline/attempt-3/report.json`、`candidate/attempt-4/report.json`（均相对上述证据根目录）；其他尝试、会话数据库、工具日志、验收 stdout/stderr 与产物全部保留。

最终候选命令为：

```powershell
& temp/complex-budget-ab-20261209-a/candidate/venv/Scripts/python.exe -I -X utf8 -B tests/manual/live_complex_budget_compare.py --repo E:/PROJECT/GenesisAI --root E:/PROJECT/GenesisAI/temp/complex-budget-ab-20261209-a --execute --variant candidate --attempt 4 --approve-generated-starters
```

驱动拒绝覆盖已有报告。该命令记录的是已执行事实，不能原地重跑已有尝试。共享预算的并发、子 Skill、未知用量与恢复验证另见 [共享预算审计](2026-12-09-shared-request-budget.md)；本次真实开发任务没有子 Skill，因此不拿它替代跨 worker 的专项证据。
