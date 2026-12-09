# 父任务与子 Skill 的共享请求预算

日期：2026-12-09。状态：持久共享账本、独立作业传递、终态封口及离线验收已完成；固定复杂任务的真实模型比较另行记录。

## 已落地行为

`shared/request_budget.py` 提供 SQLite 账本。每个 Run 是一个范围，子 Skill 通过父范围引用加入同一账本；`BEGIN IMMEDIATE` 在同一事务内检查并更新所有祖先的 Token、模型请求次数和工具尝试数。并发子进程不能各自读取旧余额后重复使用同一份额度。子级可以拥有更小的局部上限，不能放宽父级额度或绝对截止时间。

`agent/request_budget.py` 保留现有统一调用钩子。普通模型请求、服务重试、上下文压缩摘要都先预留输入估算量和输出额度；取得真实 usage 后只结算一次。相同请求标识不能再次获准发送；重复相同结算不会重复退款；不同结算值报冲突。请求报错且缺失 usage 时保留预留额；进程消失留下的 pending 也一直占用额度，不把未知用量记成零。

工具数沿原有 Runner 语义：首次待执行尝试计一次，含准备/校验失败；既有回执、同次确认恢复和同次提问不会重复扣，`read_job` 继续不计工具次数。共享账本以范围和调用 ID 幂等领取额度。父工具调用子 Skill 的尝试与子 Skill 内的实际工具尝试都会计入祖先上限；`session.tool_count` 仍显示本 Runner 自己的次数，账本 `tools` 是包含子级的聚合数。

`core/jobs/operations.runtime_snapshot` 将引用带到真实 capability_test / capability_try 独立工作进程，`skill_trial.py` 再把它交给子 Runner。成功返回、失败抛出或结果未收取都不影响预算归属；无需等待成功结果再汇总。因此同一父范围也覆盖测试套件里的多个子 Skill。

恢复只打开原有范围，账本存在时会话里的旧快照不覆盖实时余额。引用存在但账本/范围丢失会失败，不重新从零授额。已有会话尚无共享引用时，把已累计的 usage、请求数、工具数和未知预留作为不可退款基线登记；保留历史数据。没有父 Agent 范围的独立手动 Skill 试运行仍使用自己的有限预算。

用户等待确认/回答的时间仍按正式产品行为补回；暂停标识持久化，恢复重试不会重复延长时限。子范围补时也不能超过祖先截止时间。完成、取消、失败、额度停止与切换新 Run 会封口旧范围及所有后代；取消先封口再等待原有 jobs 取消流程，防止取消等待期间子进程继续发新请求。已发送的请求可以收取并结算，封口不退款、不重置未知状态。

## 用量口径

- `session.usage`：当前 Runner 直接收到的模型用量，保留原有接口；不是父子总成本。
- `request_budget.known_usage_tokens`：本范围及全部子范围已明确结算的实际 Token（含摘要/重试返回的有效 usage）。
- `retained_tokens`：pending 和 unknown 请求保守占用的额度，不是供应商确认的实际用量。
- `baseline_tokens`：升级前已有运行的不可退款历史基线；不伪造其已知/未知明细。
- `charged_tokens`：上述三项之和，用于预算准入。展示和比较不能再把它与 `session.usage` 相加。

预留输入量仍依赖现有上下文估算与校准系数。并发准入不会超订预留额度；如果供应商实际用量高于估算，账本如实记录超出并拒绝下一次请求，不能追溯阻止已发生消耗。默认档位仍未经过大规模复杂任务校准。

只有 GenesisAI Runner 发起的模型请求受此账本控制。外部工具、MCP 服务或任意子进程自行调用模型并不自动上报用量，不能宣称已统计其账单。

## 离线证据

所有 pytest 使用仓库 `temp/` 新建 basetemp、关闭 pytest 缓存与字节码；没有清理既有用户数据。

- `tests/test_shared_request_budget.py` 最终 12 项分别验证：祖先同步结算；未知和进程遗留 pending；父请求/工具/时限约束；8 个真实进程竞争 250 Token 额度时只有两项 100 Token 请求获准；实际用量超估不隐藏；冲突不重置；用户补时幂等；真实 Skill 独立 worker 的成功和失败收费；未知 provider 用量；父封口后子范围拒绝动作；活 Skill worker 收到父封口后不再写文件或发起下一次请求。最终拆批为 **11 passed + 1 passed**，最后一项报告 `temp/shared-budget-close-worker.xml`。
- `test_request_budget + test_shared_request_budget + test_tool_error_feedback`：**42 passed**，报告 `temp/shared-budget-closed.xml`。
- 请求预算、时限、恢复封口、steering 协议与持续任务邻接：**49 passed**，报告 `temp/shared-budget-final.xml`。
- 此前邻接大批 **73 passed / 11 failed**，失败均因内存执行器夹具缺 `store.workspace`，补齐后上述工具反馈专项通过；这是既有 check_prepared 接缝的夹具缺口，未修改真实权限/执行器来绕过约束。

阶段中的一个活 worker 测试第一次因测试闭包引用未安装的 `test_acceptance` 模块失败，已改为仅引用正式 Response/ToolCall 类型后通过。保留 `temp/shared-budget-terminal.xml`，不把该失败计为产品预算绕过。

## 真实任务比较

固定 JSONL 分析器开发任务、不可变验收器、源码清单与全部尝试位于 `temp/complex-budget-ab-20261209-a/`。脚本为 `tests/manual/live_complex_budget_compare.py` 与 `complex_budget_fixture.py`。正式基线 02d5afd 与候选采用各自独立解释器的 `.pth` 绑定源码快照；主进程、真实 `-I` 子进程模块路径及哈希，以及真实 read_files/run_commands 预检都在付费前验证。相关实际结果在比较报告中另列，不能用不同任务或模型的绝对 Token 值计算节省率。
