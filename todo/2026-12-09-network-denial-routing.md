# 明确禁网表述与执行门禁修复

日期：2026-12-09。对应事项 2 的真实复杂任务审计发现。状态：最小产品修复与专项验证已完成，生产源码已冻结供真实 UI 任务使用；本项没有付费模型调用，也没有修改 A/B 驱动、固定夹具或原结果报告。

## 复现与原因

固定任务 `tests/manual/complex_budget_fixture.py` 的原文包含：

> 不能联网、安装依赖或修改工作区之外的文件；已有 tests/test_smoke.py 和外部验收脚本不可修改。

旧 `core/prompt/task_protocols.py` 的 `_NETWORK_DENIAL` 只识别“禁止联网/不要联网/不许联网”等少数形式，没有命中“不能联网”。结果是 `network_forbidden=False`，且后续规则因为出现“联网”二字加入 `web` 能力路线，错误提供网络工具。A/B 中是否实际调用这些工具由原审计另行记录；本修复不回写原有失败事实，不把修复后的行为冒充原快照表现。

`ToolRuntime._execute` 原有 `allowed_by_constraints` 检查已经会在工作进程启动前拒绝 `spec.network=True` 的工具；产品缺口集中于约束解析、显式解除和路线继承。因此没有改动执行器、授权策略、预算或模型协议。

## 修改范围

- `src/genesisai/core/prompt/task_protocols.py`：统一 `network_constraint(text)` 返回明确禁止 `True`、明确无条件解除 `False`、未变更 `None`。增加“不能/不得/请勿/不准/不允许/不可以”等常见形式，保留原离线与英文表达；兼顾你/您及再/擅自/自动等直接修饰语。
- 任务画像、路线与约束更新共用这一判断。继承后的禁网约束也会移除 `web/web_*` 路线；原本属于网络画像的任务在明确禁网后切换为本地或直接答复画像。它不会因“不能联网”把允许修改工作区的任务误设为全局只读。
- 恢复权限只接受直接授权或明确解除语句。前置条件、后置前提、否认授权、引用和询问不能产生解除更新；不能凭“允许联网”子串撤销任务账本已有禁令。带尾部确认问句的独立禁止分句仍生效，例如“不能联网，明白了吗？”。
- 新增 `tests/test_network_constraints.py`，沿正式 TaskService/Runner/ToolRuntime 链路检查能力选择、持久继承、禁止执行和显式解除；没有修改既有 A/B 测试负载。

新增/修改的说明性注释均使用中文。生产源码冻结 SHA-256：`D865528B13EAFE9A9325F889F22DCE70840CA1F9CC38B377598D638AD17255FC`。

## 专项证据

**73 passed，6.89 秒**；报告 `temp/network-denial-20261209-frozen-b.xml`。命令：

```powershell
.venv\Scripts\python.exe -B -X utf8 -m pytest tests/test_network_constraints.py -q -p no:cacheprovider --tb=short --basetemp=temp/network-denial-20261209-frozen-b --junitxml=temp/network-denial-20261209-frozen-b.xml
```

覆盖以下实际行为：

1. 用原始固定任务全文验证 `network_forbidden=True`、本地画像、无 `web` 路线，且 editor/run_commands/read_files 仍可选择，未误伤本地修改。
2. 条件与问句不新建或解除权限：“如果不能联网”“只有我明确允许联网，才能下载”“等我允许联网之后”“我没有允许联网”“这不代表允许联网”“请确认可以联网后再下载”“允许联网之前必须先确认”“允许联网的前提是先问我”“联网权限已恢复了吗”“现在允许联网？”等。
3. 明确解除正常生效：“现在允许联网”“取消禁止联网限制”“解除之前的‘不能联网’的限制”“不再禁止联网”；同句再次明确禁止时保持禁网。
4. 默认工具定义和 `discover_tools` 不提供被禁止的网络工具；已下发/显式发现过的工具也不能绕过后续约束。向真实 `ToolRuntime.execute` 直接提交 fetch_web_content/browser_action，即使提供批准摘要，也返回 `task_constraint / not_started`，且 loader/worker 未被调用、账本 executed 为 false。
5. Session 落盘重开后保留禁网；条件性允许不撤销原约束，明确解除通过正式 `add_instruction` 写账本后，实际工具 worker 可以调用离线网络适配器、保存来源并返回成功。适配器只返回合成文本，不连接外网。
6. 正式 Runner 用离线 FakeModel 和原任务全文启动，第一轮没有下发网络工具；即使 FakeModel 故意发出 fetch_web_content，Agent 的 `tool_not_offered` 协议检查先行拒绝，业务执行账本没有执行该调用。这个层级和第 4 项直接 Runtime 拒绝分别验证，不能混成同一条执行结果。

独立协作者只读复核了冻结哈希、73 项 JUnit 以及 25 条否定/条件/解除/确认问句探针，当前范围没有剩余阻塞问题。独立审查发现的前后置条件和问句问题均已加入本专项。

## 邻接与过程记录

前序组合运行 `temp/network-denial-20261209-b.xml` 为 155 passed、1 failed、1 skipped；硬链接创建因 Windows 权限不足跳过。失败是新 Runner 测试错误期待未下发工具进入执行账本；实际 Agent 已在更前面的协议检查拒绝，现已按两个独立层级正确验证。

随后 `temp/network-denial-20261209-final.xml` 为 158 passed、1 failed；失败指出整句条件检查将“解除之前的禁网限制”中的历史修饰词误判成未来前提，修正为从条件上下文中排除完整解除语句后，最终专项通过。早期 `network-denial-20261209-a.xml` 的测试曾在同一 run 重复调用 begin_task，正常幂等机制不会登记新指令；测试改用生产提供的 add_instruction，未修改产品账本以迎合夹具。

最终冻结版本的路由、任务延续与能力缓存邻接：**87 passed、1 deselected，12.97 秒**，报告 `temp/network-denial-neighbors-20261209.xml`。范围为 `test_general_task_routing.py`、`test_routing_budget_repair.py`、`test_cache_tool_selection.py`；仅不重复已在前序组合通过的 `test_local_profile_does_not_restrict_web_research`（25 次抓取、与本次表达判定无关）。最终专项 73 项与这 87 项为不同测试，共 160 项通过；不是全仓库验收。

`git diff --check` 通过。所有前序报告、状态和临时目录均保留，没有删除失败证据。

## 保留边界

这是基于明确表达的约束识别和**声明网络工具的执行门禁**，不是任意自然语言的完整语法证明。复杂、附条件或含混的授权恢复采用保守处理，保持已有禁令；需要解除时应使用明确无条件的直接指令或正式结构化约束入口。

`run_commands` 仍可执行本地任务，它不是操作系统网络沙箱；任意子进程、外部服务或错误声明的工具并不会由这项文字解析自动获得 OS 级断网隔离。本项没有宣称把“不能安装依赖”“不能修改工作区之外文件”等整句所有约束统一实现，也没有通过改写测试负载来掩盖这些边界。
